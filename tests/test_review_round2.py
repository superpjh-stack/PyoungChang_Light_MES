"""MIG-28: list paging and search, bulk master registration, per-order statements, ERP layout, review list."""
import re
from io import BytesIO

from openpyxl import Workbook
from test_source_data import HEAD, ROW, source
from test_workflow import ADMIN, OP, invoice, ok, row, setup, ship

from kkotsuni.db.repositories import insert
from kkotsuni.services.source_data import ingest


def test_lists_are_paged_and_searchable(client, db):
    insert(db, 'customer', {'customer_code': 'C', 'name': '테스트 거래처'})
    for i in range(1, 26):
        insert(db, 'product', {'product_code': f'P{i:02d}', 'name': ('총각김치' if i <= 3 else '배추김치') + str(i),
                               'spec': '5kg', 'default_price': None if i <= 2 else 1000,
                               'tax_review_required': i == 3})
    page = client.get('/products').text
    assert '전체 25건 중 1–10 · 1 / 3쪽' in page and 'href="/products?page=2"' in page
    assert [p['product_code'] for p in ok(client.get('/api/products', params={'q': '총각'}))] == ['P01', 'P02', 'P03']
    assert ok(client.get('/api/products', params={'q': '%'})) == []  # wildcard characters are literal
    assert [p['product_code'] for p in ok(client.get('/api/products', params={'needsReview': 'true'}))] == ['P01', 'P02', 'P03']
    assert '전체 3건 중 1–3' in client.get('/products?q=총각').text
    assert len(ok(client.get('/api/customers', params={'q': 'c'}))) == 1

    insert(db, 'order_hdr', {'order_no': 'O1', 'customer_code': 'C', 'order_date': '2026-10-01', 'ship_due_date': '2026-10-02'})
    for i in range(1, 13):
        insert(db, 'order_dtl', {'order_no': 'O1', 'line_no': i, 'raw_product_name': f'미매핑{i:02d}', 'quantity': 1})
    mapping = client.get('/mapping').text
    assert '전체 12건 중 1–10 · 1 / 2쪽' in mapping and mapping.count('<h2>매핑 확정') == 10
    assert client.get('/mapping?page=2').text.count('<h2>매핑 확정') == 2
    assert client.get('/mapping?q=미매핑07').text.count('<h2>매핑 확정') == 1
    assert 'ppage=2' in mapping and '전체 3건 중 1–3' in client.get('/mapping?product_q=총각').text

    insert(db, 'invoice_hdr', {'invoice_no': 'I1', 'invoice_date': '2026-10-02', 'customer_code': 'C',
                               'supply_amount': 12000, 'total_amount': 12000, 'status': 'DRAFT'})
    for i in range(1, 13):
        insert(db, 'invoice_dtl', {'invoice_no': 'I1', 'product_code': f'P{i:02d}', 'quantity': 1, 'unit_price': 1000,
                                   'supply_amount': 1000, 'tax_amount': 0, 'tax_type': 'EXEMPT', 'order_no': 'O1'})
    detail = client.get('/invoices/I1').text
    def lines(text):
        return text.split('<h2>품목</h2>')[1].split('</section>')[0]

    assert '전체 12건 중 1–10 · 1 / 2쪽' in lines(detail)
    assert '/products/P10' in lines(detail) and '/products/P11' not in lines(detail)
    assert '/products/P11' in lines(client.get('/invoices/I1?page=2').text)
    printed = client.get('/invoices/I1/print').text
    assert '총각김치1 ' in printed and '배추김치12 ' in printed and '쪽 이동' not in printed  # printing keeps every line


def master_workbook(sample_supplier=False):
    wb = Workbook()
    sheets = {
        'M1_공급자·설정': [['항목', '설정 키', '필수', '샘플 값', '실제 값(기입)', '설명'],
                      ['대표자', 'SUPPLIER_CEO', '필수', '홍대표', None if sample_supplier else '김대표', None],
                      ['명세서 승인 금액 기준', 'APPROVAL_AMOUNT_THRESHOLD', '선택', '1000000', None if sample_supplier else 500000, None]],
        'M2_사용자': [['사용자ID', '이름', '역할', '담당 업무'], ['sales01', '영업', 'OPERATOR', None]],
        'M3_거래처': [['거래처코드', '거래처명', '사업자등록번호', '담당자', '담당자 연락처', 'ERP 거래처코드', '명세서 승인 필요'],
                   ['C1', '거래처', None, None, None, 'ERP-C1', '0'],
                   ['C2', '새 거래처', '111-11-11111', None, None, None, '1']],
        'M4_납품처': [['거래처코드', '납품처명', '주소', '수령인', '수령인 연락처', '기본 납품처'],
                   ['C2', '물류센터', '강원 평창군', None, None, '1'],
                   ['NOPE', '없는 거래처 창고', '어딘가', '받는사람', None, '0']],
        'M5_제품': [['제품코드', '제품명', '규격', '단위', '과세구분', 'ERP 품목코드', '포장단위', '포장 입수(중량)', '기본 단가', '확인 사항'],
                  ['P1', '배추김치 10kg', None, None, '면세', None, None, 10, 38000, '확인 필요'],
                  ['P2', '새 제품', '5kg', 'EA', 'EXEMPT', None, None, None, None, None],
                  ['P3', '세율 오류', None, None, '영세', None, None, None, None, None]],
        'M6_거래처단가': [['거래처코드', '제품코드', '단가', '적용 시작일'],
                     ['C1', 'P1', 35000, '2026-11-01'],
                     ['C1', 'P9', 1, '2026-11-01']],
        'T1_주문내역서': [['주문일자'], ['2026-11-01']],
    }
    wb.remove(wb.active)
    for title, rows in sheets.items():
        ws = wb.create_sheet(title)
        for values in rows:
            ws.append(values)
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def test_master_workbook_is_previewed_then_applied_and_blank_cells_keep_values(client, db):
    setup(client)
    files = {'file': ('양식.xlsx', master_workbook())}
    assert client.post('/api/master-upload', files=files, headers=OP).status_code == 403
    preview = ok(client.post('/api/master-upload', files=files, headers=ADMIN))
    counts = {s['sheet'][:2]: s for s in preview['sheets']}
    assert preview['applied'] is False and set(counts) == {'M1', 'M3', 'M4', 'M5', 'M6'}
    assert (counts['M3']['createdCount'], counts['M3']['updatedCount']) == (1, 1)
    assert (counts['M5']['createdCount'], counts['M5']['updatedCount'], counts['M5']['errorCount']) == (1, 1, 1)
    assert counts['M4']['createdCount'] == 1 and counts['M6']['createdCount'] == 1 and counts['M1']['createdCount'] + counts['M1']['updatedCount'] == 2
    # Errors name the sheet and row only; row contents (names, phones) are never echoed.
    assert {(e['sheet'][:2], e['rowNumber']) for e in preview['errors']} == {('M4', 3), ('M5', 4), ('M6', 3)}
    assert all(set(e) == {'sheet', 'rowNumber', 'reason'} for e in preview['errors'])
    assert '받는사람' not in str(preview) and '사용자 화면' in preview['message']
    assert db.one('SELECT count(*) AS n FROM customer')['n'] == 1  # nothing was written
    assert db.one("SELECT count(*) AS n FROM audit_log WHERE action='MASTER_UPLOAD'")['n'] == 0

    applied = ok(client.post('/api/master-upload', files=files, data={'apply': 'true'}, headers=ADMIN))
    assert applied['applied'] is True
    product = db.one("SELECT * FROM product WHERE product_code='P1'")
    assert (product['tax_type'], product['default_price'], product['pack_size'], product['name']) == ('EXEMPT', 38000, 10, '배추김치 10kg')
    assert db.one("SELECT erp_customer_code FROM customer WHERE customer_code='C1'")['erp_customer_code'] == 'ERP-C1'
    assert db.one("SELECT unit_price FROM customer_price WHERE customer_code='C1'")['unit_price'] == 35000
    assert db.one("SELECT site_name FROM delivery_site WHERE customer_code='C2'")['site_name'] == '물류센터'
    assert ok(client.get('/api/settings/supplier'))['supplier_ceo'] == '김대표'
    assert ok(client.get('/api/settings/approval-amount-threshold'))['value'] == 500000
    assert db.one("SELECT count(*) AS n FROM app_user WHERE user_id='sales01'")['n'] == 0
    assert db.one("SELECT count(*) AS n FROM audit_log WHERE action='MASTER_UPLOAD'")['n'] == 1

    again = ok(client.post('/api/master-upload', files=files, data={'apply': 'true'}, headers=ADMIN))
    assert all(s['createdCount'] == s['updatedCount'] == 0 for s in again['sheets'])
    assert db.one("SELECT count(*) AS n FROM delivery_site")['n'] == 1
    # The sample column of M1 is never read.
    ok(client.post('/api/master-upload', files={'file': ('샘플.xlsx', master_workbook(True))}, data={'apply': 'true'}, headers=ADMIN))
    assert ok(client.get('/api/settings/supplier'))['supplier_ceo'] == '김대표'
    assert client.post('/api/master-upload', files={'file': ('x.xlsx', b'not a workbook')}, headers=ADMIN).status_code == 400


def test_master_workbook_upload_from_the_settings_screen(client):
    setup(client)
    page = client.get('/settings')
    token = re.search(r'name="_csrf" value="([^"]+)"', page.text).group(1)
    assert '기준정보 양식 일괄 등록' in page.text and 'ERP Import 파일 양식 저장' in page.text
    client.post('/dev/account', data={'_csrf': token, 'user_id': 'admin1', '_return': '/settings'})
    sent = client.post('/actions', data={'_csrf': token, '_path': '/master-upload', '_return': '/settings', 'apply': 'false'},
                       files={'file': ('양식.xlsx', master_workbook())}, follow_redirects=False)
    assert sent.status_code == 303, sent.text
    result = client.get('/settings').text
    assert '처리 결과' in result and '미리보기입니다' in result and 'M5_제품' in result
    assert ok(client.get('/api/customers/C1'))['erp_customer_code'] is None


def test_statements_can_be_made_one_per_order(client):
    setup(client)
    rows = [row(customer_order_no='A-1'), row(customer_order_no='A-2', quantity=3)]
    orders, _, _ = ship(client, rows)
    assert len(orders) == 2
    query = {'invoice_date': '2026-11-05'}
    assert len(ok(client.get('/api/invoices/preview', params=query))['groups']) == 1  # default: one per customer
    groups = ok(client.get('/api/invoices/preview', params={**query, 'split_by_order': 'true'}))['groups']
    assert sorted(g['orderNos'] for g in groups) == sorted([o] for o in orders)
    made = ok(client.post('/api/invoices/generate', json={**query, 'split_by_order': True}), 201)['invoices']
    assert len(made) == 2
    totals = sorted(ok(client.get(f'/api/invoices/{no}'))['total_amount'] for no in made)
    assert totals == [330, 1100]
    assert '수주별 분리' in client.get('/invoices').text


def test_erp_file_layout_is_a_setting_and_defaults_to_the_original(client):
    setup(client)
    _, _, number, _ = invoice(client)
    path = f'/api/invoices/{number}/erp/import-file'
    original = client.get(path)
    assert original.text.splitlines()[0] == '명세서번호,거래일자,거래처코드,ERP거래처코드,품목코드,ERP품목코드,규격,수량,단위,단가,공급가액,세액,과세구분'
    assert f'{number},2026-11-05,C1,,P1,' in original.text
    layout = {'erp_columns': '전표일=invoice_date, 거래처=customer_name\n금액=line_total', 'erp_encoding': 'cp949', 'erp_date_format': 'YYYYMMDD'}
    assert client.put('/api/settings/erp-format', json=layout, headers=OP).status_code == 403
    saved = ok(client.put('/api/settings/erp-format', json=layout, headers=ADMIN))
    assert saved['erp_columns'] == '전표일=invoice_date, 거래처=customer_name, 금액=line_total'
    changed = client.get(path)
    assert changed.content.decode('cp949').splitlines() == ['전표일,거래처,금액', '20261105,거래처,1100']
    assert 'cp949' in changed.headers['content-type']
    bad = client.put('/api/settings/erp-format', json={'erp_columns': '금액=secret'}, headers=ADMIN)
    assert bad.status_code == 400 and 'line_total' in bad.text
    assert client.put('/api/settings/erp-format', json={'erp_encoding': 'latin-1'}, headers=ADMIN).status_code == 400
    ok(client.put('/api/settings/erp-format', json={'erp_columns': '', 'erp_encoding': 'utf-8', 'erp_date_format': 'YYYY-MM-DD'}, headers=ADMIN))
    assert client.get(path).content == original.content


def test_review_rows_are_listed_across_files_completed_or_closed(client, db):
    db.x("INSERT INTO app_user(user_id,name,role) VALUES ('a','관리자','ADMIN'),('v','조회','VIEWER')")
    undated = ROW.copy()
    undated[1] = undated[2] = ''
    ingest(db, source([HEAD, undated]), '거래처 발주서.xlsx')
    boxes, headers = ROW.copy(), HEAD.copy()
    headers[7], boxes[3], boxes[4], boxes[8] = '박스 수량', 'external-009', '둘째', ''
    ingest(db, source([headers, boxes]), '거래처 발주서2.xlsx')
    first, second = (r['id'] for r in db.q("SELECT id FROM source_record WHERE status='검토 필요' ORDER BY id"))
    admin = {'X-User-Id': 'a'}
    assert client.get('/source-data/review', headers={'X-User-Id': 'v'}).status_code == 403
    listing = client.get('/source-data/review', headers=admin)
    assert listing.status_code == 200 and '전체 2행' in listing.text
    assert '주문일 확인 필요 1' in listing.text and '박스 수량: 제품별 수량 확인 필요 1' in listing.text
    only = client.get('/source-data/review', params={'issue': '박스 수량'}, headers=admin).text
    assert f'/source-data/rows/{second}/edit' in only and f'/source-data/rows/{first}/edit' not in only
    form = client.get(f'/source-data/rows/{first}/edit', headers=admin)
    assert '원본에 주문일이 없습니다' in form.text and '검토 종료' in form.text
    token = re.search(r'name="_csrf" value="([^"]+)"', form.text).group(1)
    values = {'_csrf': token, 'customer_name': '거래처', 'order_date': '', 'ship_due_date': '',
              'raw_product_name': '배추김치', 'quantity': '2', 'quantity_kind': '제품'}
    kept = client.post(f'/source-data/rows/{first}/edit', data=values, headers=admin, follow_redirects=False)
    assert kept.status_code == 303 and kept.headers['location'] == f'/source-data/rows/{first}/edit'
    assert '아직 등록되지 않았습니다' in client.get(kept.headers['location'], headers=admin).text
    done = client.post(f'/source-data/rows/{first}/edit', data={**values, 'order_date': '2026-10-10', 'ship_due_date': '2026-10-12'},
                       headers=admin, follow_redirects=False)
    assert done.headers['location'] == '/source-data/review'
    assert db.one('SELECT status,order_no FROM source_record WHERE id=%s', (first,))['status'] == '등록'
    assert db.one('SELECT count(*) AS n FROM order_hdr')['n'] == 1
    assert client.post(f'/source-data/rows/{second}/close', data={'_csrf': token, 'reason': ''}, headers=admin).status_code == 400
    closed = client.post(f'/source-data/rows/{second}/close', data={'_csrf': token, 'reason': '취소된 주문'}, headers=admin, follow_redirects=False)
    assert closed.headers['location'] == '/source-data/review'
    row_after = db.one('SELECT status,issue FROM source_record WHERE id=%s', (second,))
    assert row_after == {'status': '범위 제외', 'issue': '검토 종료: 취소된 주문'}
    assert db.one("SELECT detail FROM audit_log WHERE action='REVIEW_CLOSE'")['detail'] == '취소된 주문'
    assert client.post(f'/source-data/rows/{second}/close', data={'_csrf': token, 'reason': '다시'}, headers=admin).status_code == 409
    assert '검토할 행이 없습니다' in client.get('/source-data/review', headers=admin).text


def test_parcel_orders_always_get_one_statement_each(client):
    setup(client)
    rows = [row(customer_order_no='T-1', ship_method='택배'), row(customer_order_no='T-2', ship_method='택배', quantity=3),
            row(customer_order_no='D-1', ship_method='직송'), row(customer_order_no='D-2', ship_method='직송')]
    orders, _, _ = ship(client, rows)
    assert len(orders) == 4
    groups = ok(client.get('/api/invoices/preview', params={'invoice_date': '2026-11-05'}))['groups']
    assert sorted(len(g['orderNos']) for g in groups) == [1, 1, 2]  # two parcel statements, one for the direct orders
    made = ok(client.post('/api/invoices/generate', json={'invoice_date': '2026-11-05'}), 201)
    assert len(made['invoices']) == 3 and made['excludedOrders'] == []
    assert sorted(ok(client.get(f'/api/invoices/{no}'))['total_amount'] for no in made['invoices']) == [330, 1100, 2200]
