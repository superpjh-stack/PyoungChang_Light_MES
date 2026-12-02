"""MIG-31: the company's current workbooks applied as data. Fictitious values in the company layout."""

from io import BytesIO

from openpyxl import Workbook

from kkotsuni.services.current_forms import apply, derive, read_postal, read_reference

DAY = "2026-12-19"
# 「4.참조」 C/D/E (판매 품명 → 코드, 단가) and M/N (거래처 상품명 → 자사 상품명)
SALES = [
    ("절임배추 20kg", "P-B20", 53600),
    ("[예약]햇배추 절임 20kg", "P-B20", 53600),
    ("파김치 1.2kg", "P-PA", 14400),
    ("황태김치 2.5kg", "P-HT", 20800),
    ("총각김치 5kg", "P-CG", 33600),
    ("특산 황태김치 2.5kg", "P-HT", 20800),  # the company file prints this one as 총각김치: must not become an alias
]
NAMES = [
    ("절임배추 20kg", "절임배추 20kg"),
    ("[예약]햇배추 절임 20kg", "절임배추 20kg"),
    ("파김치 1.2kg", "파김치 1.2kg"),
    ("황태김치 2.5kg", "황태김치 2.5kg"),
    ("총각김치 5kg", "총각김치 5kg"),
    ("특산 황태김치 2.5kg", "총각김치 5kg"),
]
ORDERS = [  # B 업체명, D 수취인, E 전화, G 주소, H 품명, I 수량, J 배송메세지
    ("가거래처", "가", "010-0000-0001", "주소1", "[예약]햇배추 절임 20kg", 2, "메모1"),
    ("가거래처", "나", "010-0000-0002", "주소2", "파김치 1.2kg", 1, "메모2"),
    ("가거래처", "나", "010-0000-0002", "주소2", "황태김치 2.5kg", 1, "메모2"),
    ("나거래처", "다", "010-0000-0003", "주소3", "총각김치 5kg", 1, "메모3"),
]


def save(book):
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def krep():
    book = Workbook()
    upload = book.active
    upload.title = "1.파일입력"
    upload["N1"], upload["O1"] = "가거래처", "00001"
    upload["N2"], upload["O2"] = "나거래처", "00002"
    expected = [("00001", "P-B20", 2, 53600), ("00001", "P-PA", 1, 14400), ("00001", "P-HT", 1, 20800), ("00002", "P-CG", 1, 33600)]
    for i, (customer, item, qty, price) in enumerate(expected, 9):
        for col, value in {"E": customer, "M": item, "P": qty, "Q": price, "S": qty * price}.items():
            upload[f"{col}{i}"] = value
    orders = book.create_sheet("2.발주서(수동-업로드)")
    orders.append(["송장번호\n(공란)", "업체명", "출고일", "수취인명", "수취인 \n전화번호", "수취인\n전화번호2", "주소", "품명", "수량",
                   "배송메세지", "규격\n(공란)", "포장재\n(공란)"])
    for company, receiver, phone, address, name, qty, message in ORDERS:
        orders.append([None, company, DAY, receiver, phone, None, address, name, qty, message])
    ref = book.create_sheet("4.참조")
    ref["G3"], ref["H3"], ref["I3"] = "가거래처", "가거래처", "00001"
    for i, (raw, code, price) in enumerate(SALES, 3):
        ref[f"C{i}"], ref[f"D{i}"], ref[f"E{i}"] = raw, code, price
    for i, (raw, own) in enumerate(NAMES, 3):
        ref[f"M{i}"], ref[f"N{i}"] = raw, own
    return save(book)


def postal(rows):
    book = Workbook()
    sheet = book.active
    sheet.title = "우체국"
    sheet.append(["운송장번호", "업체", "날짜", "이름", "핸드폰", "연락처2", "주 소2", "품명", "수량", "배송메세지"])
    for company, receiver, label, qty in rows:
        sheet.append([None, company, DAY, receiver, None, None, None, label, qty])
    return save(book)


BEFORE = [("가거래처", "가", "절임배추 20kg", 2), ("가거래처", "나", "파김치 1.2kg", 1), ("가거래처", "나", "황태김치 2.5kg", 1),
          ("나거래처", "다", "총각김치 5kg", 1)]
AFTER = [("가거래처", "가", "절임배추 20kg", 1), ("가거래처", "가", "절임배추 20kg", 1),
         ("가거래처", "나", "파김치 1.2kg+황태김치 2.5kg", 1), ("나거래처", "다", "총각김치 5kg", 1)]


def test_reference_tables_are_read_with_conflicts_left_out():
    ref = read_reference(krep())
    assert ref["customers"] == {"가거래처": "00001", "나거래처": "00002"} and len(ref["orders"]) == 4
    plan = derive(ref, read_postal(postal(BEFORE)), read_postal(postal(AFTER)))
    assert plan["ship_alone"] == {"P-B20"}
    assert plan["parcel_names"]["P-HT"] == "황태김치 2.5kg" and plan["prices"]["P-B20"] == 53600
    assert [c["raw"] for c in plan["alias_conflicts"]] == ["특산 황태김치 2.5kg"]


def test_apply_follows_the_company_order_of_work_and_matches_its_outputs(db):
    db.x("INSERT INTO app_user(user_id,name,role) VALUES ('admin','관리자','ADMIN')")
    for code, name in [("P-B20", "절임배추20kg"), ("P-PA", "파김치1.2kg"), ("P-HT", "황태김치2.5kg"), ("P-CG", "총각김치5kg")]:
        db.x("INSERT INTO product(product_code,name,erp_item_code,tax_type) VALUES (%s,%s,%s,'EXEMPT')", (code, name, code))
    admin = db.one("SELECT * FROM app_user")
    files = {"2": krep(), "4": postal(BEFORE), "5": postal(AFTER)}
    report = apply(db, files, admin)
    text = "\n".join(report)
    assert "우체국 송장출력: MES 4행 / 5번 4행 — 업체·수취인·품명·수량 모두 일치" in text, text
    assert "ERP 판매입력: MES 수주 4줄 / 「1.파일입력」 4줄(176,000원) — 거래처코드·품목코드·수량·단가·공급가액 모두 일치" in text, text
    assert db.one("SELECT erp_customer_code FROM customer WHERE name='나거래처'")["erp_customer_code"] == "00002"
    product = db.one("SELECT * FROM product WHERE product_code='P-B20'")
    assert product["ship_alone"] and product["parcel_name"] == "절임배추 20kg" and product["default_price"] == 53600
    assert not db.one("SELECT 1 FROM product_alias WHERE raw_name='특산 황태김치 2.5kg'")
    assert db.one("SELECT count(*) AS n FROM order_hdr WHERE status='SHIP_ORDERED'")["n"] == 4
    # Running again neither duplicates the orders nor the aliases.
    again = "\n".join(apply(db, files, admin))
    assert "이미 가져옴" in again and "새로 등록 0건" in again
    assert db.one("SELECT count(*) AS n FROM order_hdr")["n"] == 4
