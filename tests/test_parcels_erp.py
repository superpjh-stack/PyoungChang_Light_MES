"""MIG-30: 평창올푸드 발주·출고 업무분석 흐름 (1번 공통 발주서 → ERP 판매입력 → 우체국 송장출력 → 송장 회신).

The example is the one traced in the analysis deck: 이어온·식품명인체험홍보관·한화리조트, six ERP
sales lines (368,000원) that become eight post-office labels after the merged-shipment step.
Recipients here are fictitious.
"""

from io import BytesIO
from urllib.parse import unquote

from openpyxl import Workbook, load_workbook

from kkotsuni.services.parcels import pack
from kkotsuni.services.source_data import ingest
from tests.test_workflow import COLUMNS, ok

OP = {"X-User-Id": "op1"}
DAY = "2026-12-19"
CUSTOMERS = [("C-EO", "이어온", "00645"), ("C-SP", "식품명인체험홍보관", "00395"), ("C-HW", "한화리조트", "00172")]
PRODUCTS = [
    ("S-KK-0012-B20", "절임배추 20kg", 53600, True),
    ("S-KK-0021-P12", "파김치 1.2kg", 14400, False),
    ("S-KK-0031-H25", "고랭지 황태김치 2.5kg", 20800, False),
    ("S-KK-0041-C05", "총각김치 5kg", 33600, False),
    ("S-KK-0031-H05", "고랭지 황태김치 5kg", 31200, False),
]
# (customer, order no, receiver, phone, address, raw product name, qty, message)
ORDERS = [
    ("C-EO", "EO-1", "가수령", "010-1111-0001", "주소 1", "[예약판매]가을 고랭지 햇배추 절임 김장배추 20kg", 2, "발송 예정일: 2026-11-19"),
    ("C-EO", "EO-2", "나수령", "010-1111-0002", "주소 2", "파김치 1.2kg", 1, "발송 예정일: 2026-11-19"),
    ("C-EO", "EO-2", "나수령", "010-1111-0002", "주소 2", "고랭지 황태김치 2.5kg", 1, "발송 예정일: 2026-11-19"),
    ("C-SP", "SP-1", "다수령", "010-1111-0003", "주소 3", "총각김치 5kg", 1, "문 앞에 놓아주세요"),
    ("C-SP", "SP-2", "라수령", "010-1111-0004", "주소 4", "고랭지 황태김치 5kg", 1, "배송 전 미리 연락해 주세요"),
    ("C-HW", "HW-1", "마수령", "010-1111-0005", "주소 5", "절임배추 20kg", 3, "보내는 사람 : 담당자"),
]


def label(customer, name, qty, alone=False, receiver="수령인"):
    return {
        "customer_name": customer, "ship_date": DAY, "receiver_name": receiver, "receiver_phone": "010",
        "receiver_phone2": "", "delivery_address": "주소", "note": "", "label": name, "quantity": qty,
        "ship_alone": alone, "order_no": f"{customer}-{receiver}",
    }


def test_merge_rule_reproduces_the_company_example():
    rows = pack([
        label("이어온", "절임배추 20kg", 2, True, "가"),
        label("이어온", "파김치 1.2kg", 1, receiver="나"),
        label("이어온", "고랭지 황태김치 2.5kg", 1, receiver="나"),
        label("식품명인체험홍보관", "총각김치 5kg", 1, receiver="다"),
        label("식품명인체험홍보관", "고랭지 황태김치 5kg", 1, receiver="라"),
        label("한화리조트", "절임배추 20kg", 3, True, "마"),
    ])
    assert [(r["label"], r["quantity"]) for r in rows] == [
        ("절임배추 20kg", 1), ("절임배추 20kg", 1),
        ("파김치 1.2kg+고랭지 황태김치 2.5kg", 1),
        ("총각김치 5kg", 1), ("고랭지 황태김치 5kg", 1),
        ("절임배추 20kg", 1), ("절임배추 20kg", 1), ("절임배추 20kg", 1),
    ]
    # A merged item ordered twice keeps its count in the name; a lone small item keeps its quantity.
    merged = pack([label("A", "파김치", 2), label("A", "백김치", 1), label("B", "총각김치", 3, receiver="x")])
    assert [(r["label"], r["quantity"]) for r in merged] == [("파김치×2+백김치", 1), ("총각김치", 3)]


def order_file():
    book = Workbook()
    sheet = book.active
    sheet.append([h for _, h in COLUMNS])
    for customer, no, receiver, phone, address, raw, qty, message in ORDERS:
        values = {
            "order_date": "2026-12-01", "customer_code": customer, "receiver_name": receiver, "receiver_phone": phone,
            "delivery_address": address, "raw_product_name": raw, "quantity": qty, "ship_due_date": DAY,
            "ship_method": "택배", "customer_order_no": no, "note": message,
        }
        sheet.append([values.get(k) for k, _ in COLUMNS])
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def prepare(client, erp_codes=True):
    ok(client.post("/api/users", json={"user_id": "op1", "name": "운영", "role": "OPERATOR"}), 201)
    for code, name, erp in CUSTOMERS:
        ok(client.post("/api/customers", json={"customer_code": code, "name": name, "erp_customer_code": erp if erp_codes else None}), 201)
    for code, name, price, alone in PRODUCTS:
        ok(client.post("/api/products", json={"product_code": code, "name": name, "default_price": price, "tax_type": "EXEMPT",
                                              "erp_item_code": code, "ship_alone": alone}), 201)
    for customer, _, _, _, _, raw, _, _ in ORDERS:
        product = "S-KK-0012-B20" if "절임" in raw else next(p[0] for p in PRODUCTS if p[1] in raw)
        client.post("/api/product-aliases", json={"customer_code": customer, "raw_name": raw, "product_code": product})
    parsed = ok(client.post("/api/orders/upload/preview", files={"file": ("orders.xlsx", order_file())}))
    assert parsed["errorCount"] == 0, parsed
    numbers = ok(client.post("/api/orders/upload/commit", json={"rows": parsed["rows"]}), 201)["orders"]
    for number in numbers:
        ok(client.post(f"/api/orders/{number}/confirm"))
    ship_orders = ok(client.post("/api/ship-orders/generate", json={"ship_date": DAY}), 201)["shipOrders"]
    return numbers, ship_orders


def test_postal_file_and_tracking_reply(client):
    numbers, _ = prepare(client)
    preview = ok(client.get("/api/parcels/postal", params={"ship_date": DAY}))
    assert len(preview) == 8 and "핸드폰" not in preview[0]
    response = client.get("/api/parcels/postal-file", params={"ship_date": DAY})
    assert response.status_code == 200, response.text
    sheet = load_workbook(BytesIO(response.content))["우체국"]
    assert [c.value for c in sheet[1]] == ["운송장번호", "업체", "날짜", "이름", "핸드폰", "연락처2", "주 소2", "품명", "수량",
                                          "배송메세지", "규격", "박스코드", "우편번호", "비고"]
    body = [[c.value for c in row] for row in sheet.iter_rows(min_row=2)]
    assert len(body) == 8
    assert [(r[1], r[7], r[8]) for r in body][:3] == [
        ("식품명인체험홍보관", "총각김치 5kg", 1), ("식품명인체험홍보관", "고랭지 황태김치 5kg", 1), ("이어온", "절임배추 20kg", 1)]
    merged = next(r for r in body if "+" in r[7])
    assert merged[7] == "파김치 1.2kg+고랭지 황태김치 2.5kg" and merged[8] == 1 and merged[9] == "발송 예정일: 2026-11-19"
    assert sum(1 for r in body if r[7] == "절임배추 20kg") == 5

    # The floor fills column A and sends the same file back.
    for index, row in enumerate(sheet.iter_rows(min_row=2), 1):
        row[0].value = f"60000000{index:02d}" if index != 8 else None
    out = BytesIO()
    sheet.parent.save(out)
    assert client.post("/api/parcels/tracking", files={"file": ("reply.xlsx", out.getvalue())}).status_code == 401
    result = ok(client.post("/api/parcels/tracking", headers=OP, files={"file": ("reply.xlsx", out.getvalue())}), 201)
    assert result["registered"] == 7 and len(result["skipped"]) == 1
    assert "운송장번호" in result["skipped"][0]["reason"]
    again = ok(client.post("/api/parcels/tracking", headers=OP, files={"file": ("reply.xlsx", out.getvalue())}), 201)
    assert again["registered"] == 0 and again["alreadyRegistered"] == 7
    per_order = {n: ok(client.get(f"/api/orders/{n}/parcels")) for n in numbers}
    assert sorted(len(v) for v in per_order.values()) == [1, 1, 1, 2, 2]  # 한화 3rd box has no number yet
    merged_order = next(n for n, v in per_order.items() if any("+" in (p["label_text"] or "") for p in v))
    assert len(ok(client.get(f"/api/orders/{merged_order}"))["lines"]) == 2

    # 송장회신: each customer's order form comes back with column A filled, one row per order line.
    summary = {r["업체"]: r for r in ok(client.get("/api/parcels/replies", params={"ship_date": DAY}))}
    assert summary["이어온"]["줄"] == 3 and summary["이어온"]["송장번호 있음"] == 3 and summary["이어온"]["수주"] == 2
    response = client.get("/api/parcels/reply-file", params={"ship_date": DAY, "customer_code": "C-EO"})
    assert response.status_code == 200, response.text
    assert unquote(response.headers["content-disposition"]).endswith("송장회신_이어온_2026-12-19.xlsx")
    reply = load_workbook(BytesIO(response.content))["발주서"]
    assert [c.value for c in reply[1]] == ["송장번호", "업체명", "출고일", "수취인명", "수취인 전화번호", "수취인 전화번호2", "주소",
                                         "품명", "수량", "배송메세지", "규격", "포장재"]
    lines = [[c.value for c in row] for row in reply.iter_rows(min_row=2)]
    assert [(r[0], r[3], r[7], r[8]) for r in lines] == [
        ("6000000003, 6000000004", "가수령", "[예약판매]가을 고랭지 햇배추 절임 김장배추 20kg", 2),
        ("6000000005", "나수령", "파김치 1.2kg", 1),
        ("6000000005", "나수령", "고랭지 황태김치 2.5kg", 1),
    ]
    assert lines[0][9] == "발송 예정일: 2026-11-19" and {r[1] for r in lines} == {"이어온"}
    hanwha = load_workbook(BytesIO(client.get("/api/parcels/reply-file", params={"ship_date": DAY, "customer_code": "C-HW"}).content))
    assert [c.value for c in hanwha["발주서"]["A"]][1:] == ["6000000006, 6000000007"]
    assert client.get("/api/parcels/reply-file", params={"ship_date": "2026-12-20", "customer_code": "C-EO"}).status_code == 404

    page = client.get("/ship-orders", params={"ship_date": DAY})
    assert "우체국 송장출력 양식 Excel" in page.text and "송장번호 연결" in page.text
    assert "거래처별 송장 회신" in page.text and "송장 회신 Excel · 이어온" in page.text


def test_erp_sales_input_file_matches_the_company_sheet(client):
    _, ship_orders = prepare(client)
    for ship_order in ship_orders:
        for line in ok(client.get(f"/api/ship-orders/{ship_order}"))["lines"]:
            ok(client.post(f"/api/ship-orders/lines/{line['ship_order_dtl_id']}/results",
                           json={"actual_qty": line["instructed_qty"]}), 201)
    invoices = ok(client.post("/api/invoices/generate", json={"invoice_date": DAY}), 201)["invoices"]
    assert len(invoices) == 5  # parcel orders: one statement per order (MIG-29)
    for no in invoices:
        ok(client.post(f"/api/invoices/{no}/issue", headers=OP))
    assert client.get("/api/invoices/erp/sales-input", params={"invoice_date": DAY}).status_code == 404
    ok(client.post("/api/invoices/erp/send-batch", headers=OP, json={"invoice_date": DAY}))
    response = client.get("/api/invoices/erp/sales-input", params={"invoice_date": DAY})
    assert response.status_code == 200, response.text
    sheet = load_workbook(BytesIO(response.content))["1.파일입력"]
    assert sheet["A1"].value == "판매입력 자료입력" and sheet["M8"].value == "품목코드" and sheet["AB8"].value.startswith("(세금)")
    rows = [[c.value for c in row] for row in sheet.iter_rows(min_row=9, max_col=28)]
    assert len(rows) == 6
    assert {r[0] for r in rows} == {20261219} and sorted({r[1] for r in rows}) == [1, 2, 3, 4, 5]
    assert {(r[2], r[3], r[11], r[17], r[21]) for r in rows} == {(1, 3, 4, 1, 6)}
    assert sum(r[20] for r in rows) == 368000 and sum(r[15] for r in rows) == 9
    first = next(r for r in rows if r[12] == "S-KK-0012-B20" and r[4] == "00645")
    assert first[13] == "[예약판매]가을 고랭지 햇배추 절임 김장배추 20kg"
    assert (first[15], first[16], first[18], first[19], first[20], first[23]) == (2, 53600, 107200, None, 107200, "가수령")
    one = client.get(f"/api/invoices/{invoices[0]}/erp/sales-input")
    assert one.status_code == 200
    assert "ERP 판매입력 Excel" in client.get(f"/invoices/{invoices[0]}").text


def test_erp_sales_input_requires_erp_codes(client):
    prepare(client, erp_codes=False)
    for ship_order in ok(client.get("/api/ship-orders")):
        for line in ok(client.get(f"/api/ship-orders/{ship_order['ship_order_no']}"))["lines"]:
            ok(client.post(f"/api/ship-orders/lines/{line['ship_order_dtl_id']}/results",
                           json={"actual_qty": line["instructed_qty"]}), 201)
    no = ok(client.post("/api/invoices/generate", json={"invoice_date": DAY}), 201)["invoices"][0]
    response = client.get(f"/api/invoices/{no}/erp/sales-input")
    assert response.status_code == 422 and "ERP 거래처코드" in response.text


def test_common_order_form_is_imported_with_both_phones(db):
    book = Workbook()
    sheet = book.active
    sheet.title = "발주서"
    sheet.append(["송장번호\n(공란)", "업체명\n(공란)", "출고일", "수취인명", "수취인 \n전화번호", "수취인\n전화번호2", "주소", "품명",
                  "수량", "배송메세지", "규격\n(공란)", "포장재\n(공란)"])
    sheet.append([None, "이어온", DAY, "가수령", "010-1111-0001", "010-2222-0001", "주소 1", "파김치 1.2kg", 1, "문 앞"])
    out = BytesIO()
    book.save(out)
    ingest(db, out.getvalue(), "1. 업체발주서_양식파일.xlsx")
    order = db.one("SELECT * FROM order_hdr")
    assert order["receiver_phone"] == "010-1111-0001" and order["receiver_phone2"] == "010-2222-0001"
    assert str(order["ship_due_date"]) == DAY and str(order["order_date"]) == DAY  # MIG-24 date fill
    assert db.one("SELECT raw_product_name, quantity FROM order_dtl")["raw_product_name"] == "파김치 1.2kg"
