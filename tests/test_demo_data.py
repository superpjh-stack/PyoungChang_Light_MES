from kkotsuni.db.repositories import insert
from tools.prepare_demo_data import kilograms, run


def shipped_order(db, no, date, product, price):
    insert(db, 'order_hdr', {'order_no': no, 'customer_code': 'C', 'order_date': date,
                             'ship_due_date': date, 'status': 'SHIPPED'})
    insert(db, 'order_dtl', {'order_no': no, 'line_no': 1, 'raw_product_name': product, 'product_code': product,
                             'quantity': 2, 'unit_price': price, 'amount': price and price * 2})
    ship = 'S-' + no
    insert(db, 'ship_order', {'ship_order_no': ship, 'customer_code': 'C', 'ship_date': date})
    insert(db, 'ship_order_dtl', {'ship_order_no': ship, 'product_code': product, 'instructed_qty': 2})
    sid = db.one('SELECT ship_order_dtl_id AS id FROM ship_order_dtl WHERE ship_order_no=%s', (ship,))['id']
    insert(db, 'ship_order_src', {'ship_order_dtl_id': sid, 'order_no': no, 'order_line_no': 1, 'allocated_qty': 2})
    insert(db, 'ship_result', {'ship_order_dtl_id': sid, 'actual_qty': 2})


def test_weight_is_read_from_spec_only_when_unambiguous():
    assert str(kilograms('10kg')) == '10' and str(kilograms('650g')) == '0.65' and str(kilograms(' 2.5 KG ')) == '2.5'
    assert kilograms('세트(3종)') is None and kilograms('1EA') is None and kilograms(None) is None


def test_demo_preparation_is_dry_run_by_default_and_records_assumptions(client, db):
    insert(db, 'app_user', {'user_id': 'admin', 'name': '관리자', 'role': 'ADMIN'})
    insert(db, 'customer', {'customer_code': 'C', 'name': '테스트 거래처', 'approval_required': 1})
    for code, spec in (('A', '10kg'), ('B', '5kg'), ('SET', '세트(3종)')):
        insert(db, 'product', {'product_code': code, 'name': '김치' + code, 'spec': spec, 'tax_review_required': True})
    shipped_order(db, 'O1', '2026-10-01', 'A', 30000)
    shipped_order(db, 'O2', '2026-10-02', 'B', None)
    shipped_order(db, 'O3', '2026-10-03', 'B', None)
    shipped_order(db, 'O4', '2026-10-04', 'B', None)

    run(db, False)
    assert db.one('SELECT count(*) AS n FROM invoice_hdr')['n'] == 0
    assert db.one('SELECT count(*) AS n FROM product WHERE tax_review_required')['n'] == 3
    assert db.one('SELECT count(*) AS n FROM work_note')['n'] == 0

    run(db, True, hold=['2026-10-03:C'], draft=['2026-10-04:C'])
    a, b, kept = (db.one('SELECT * FROM product WHERE product_code=%s', (c,)) for c in ('A', 'B', 'SET'))
    assert a['default_price'] == 30000 and a['pack_size'] == 10 and a['tax_type'] == 'EXEMPT'
    # 30,000원/10kg → 3,000원/kg, so the 5kg product is assumed at 15,000원.
    assert b['default_price'] == 15000 and b['tax_review_required'] is False
    assert kept['tax_review_required'] is True and kept['default_price'] is None
    invoices = {r['invoice_date'].isoformat(): r for r in db.q('SELECT * FROM invoice_hdr')}
    assert set(invoices) == {'2026-10-01', '2026-10-02', '2026-10-04'}
    assert invoices['2026-10-02']['status'] == 'ISSUED' and invoices['2026-10-02']['total_amount'] == 30000
    assert invoices['2026-10-02']['tax_amount'] == 0
    assert invoices['2026-10-04']['status'] == 'DRAFT'
    assert db.one("SELECT count(*) AS n FROM invoice_approval_log")['n'] == 2
    assert db.one("SELECT status FROM order_hdr WHERE order_no='O3'")['status'] == 'SHIPPED'
    assert db.one("SELECT unit_price FROM order_dtl WHERE order_no='O2'")['unit_price'] is None
    note = db.one('SELECT * FROM work_note')
    assert '가정' in note['body'] and '000-00-00000' in note['body'] and 'SET' in note['body']
    assert client.get('/api/settings/supplier').json()['supplier_biz_reg_no'] == '000-00-00000'
    pdf = client.get(f"/api/invoices/{invoices['2026-10-02']['invoice_no']}/pdf")
    assert pdf.status_code == 200 and pdf.content[:4] == b'%PDF'

    run(db, True)  # a second run must not create another set of statements or overwrite prices
    assert db.one('SELECT count(*) AS n FROM invoice_hdr')['n'] == 3
    assert db.one("SELECT default_price FROM product WHERE product_code='B'")['default_price'] == 15000


def test_bulk_confirm_keeps_unmapped_orders_and_reports_the_reason(client, db):
    insert(db, 'customer', {'customer_code': 'C', 'name': '테스트 거래처'})
    insert(db, 'customer', {'customer_code': 'D', 'name': '다른 거래처'})
    insert(db, 'product', {'product_code': 'P', 'name': '김치'})
    for no, customer, product, status in (('OK1', 'C', 'P', 'RECEIVED'), ('OK2', 'D', 'P', 'RECEIVED'),
                                          ('BAD', 'C', None, 'RECEIVED'), ('DONE', 'C', 'P', 'SHIPPED')):
        insert(db, 'order_hdr', {'order_no': no, 'customer_code': customer, 'order_date': '2026-10-01',
                                 'ship_due_date': '2026-10-02', 'status': status})
        insert(db, 'order_dtl', {'order_no': no, 'line_no': 1, 'raw_product_name': '모르는 김치',
                                 'product_code': product, 'quantity': 1})
    only_c = client.post('/api/orders/confirm-bulk', json={'customer_code': 'C'}).json()
    assert only_c['orderNos'] == ['OK1'] and only_c['errorCount'] == 1
    assert only_c['errors'][0]['order_no'] == 'BAD' and '매핑되지 않았습니다' in only_c['errors'][0]['reason']
    rest = client.post('/api/orders/confirm-bulk', json={}).json()
    assert rest['orderNos'] == ['OK2'] and rest['confirmedCount'] == 1
    states = {r['order_no']: r['status'] for r in db.q('SELECT order_no,status FROM order_hdr')}
    assert states == {'OK1': 'CONFIRMED', 'OK2': 'CONFIRMED', 'BAD': 'RECEIVED', 'DONE': 'SHIPPED'}
    assert db.one("SELECT count(*) AS n FROM order_status_log WHERE order_no='OK1'")['n'] == 1
    assert '접수 수주 일괄 확정' in client.get('/orders').text
    insert(db, 'app_user', {'user_id': 'v', 'name': '조회', 'role': 'VIEWER'})
    assert client.post('/api/orders/confirm-bulk', json={}, headers={'X-User-Id': 'v'}).status_code == 403


def test_demo_notice_shows_on_screens_and_statement_until_cleared(client, db):
    assert 'demo-notice' not in client.get('/orders').text
    insert(db, 'app_user', {'user_id': 'admin', 'name': '관리자', 'role': 'ADMIN'})
    insert(db, 'app_user', {'user_id': 'op', 'name': '담당', 'role': 'OPERATOR'})
    assert client.put('/api/settings/demo-notice', json={'demo_notice': 'x'}, headers={'X-User-Id': 'op'}).status_code == 403
    admin = {'X-User-Id': 'admin'}
    assert client.put('/api/settings/demo-notice', json={'demo_notice': '금액은 실제 값이 아닙니다'}, headers=admin).status_code == 200
    for path in ('/', '/orders', '/invoices', '/settings'):
        assert '금액은 실제 값이 아닙니다' in client.get(path).text, path
    from kkotsuni.integrations import invoice_pdf
    from kkotsuni.services import invoices
    insert(db, 'customer', {'customer_code': 'C', 'name': '테스트 거래처'})
    insert(db, 'invoice_hdr', {'invoice_no': 'I', 'invoice_date': '2026-10-31', 'customer_code': 'C',
                               'supply_amount': 0, 'total_amount': 0, 'status': 'DRAFT'})
    supplier = {**invoices.supplier(db), 'demo_notice': invoices.demo_notice(db)}
    assert '※ 금액은 실제 값이 아닙니다' in invoice_pdf.html(invoices.get(db, 'I'), supplier)
    assert '※' not in invoice_pdf.html(invoices.get(db, 'I'), invoices.supplier(db))
    client.put('/api/settings/demo-notice', json={'demo_notice': ''}, headers=admin)
    assert 'demo-notice' not in client.get('/orders').text


def test_demo_snapshot_is_refused_outside_a_prepared_demo_database():
    import pytest

    from kkotsuni.app.errors import BusinessError
    from kkotsuni.app.settings import Settings
    from tools.demo_snapshot import check_demo, snapshot_name, with_database

    url = 'postgresql://u@127.0.0.1:5432/kkotsuni_x'
    assert snapshot_name(url) == 'kkotsuni_x_demo_snapshot'
    assert with_database(url, 'postgres') == 'postgresql://u@127.0.0.1:5432/postgres'
    check_demo(Settings(database_url=url, dev_auth=True), '안내')
    for settings, notice in ((Settings(database_url=url, dev_auth=False), '안내'),
                             (Settings(database_url=url, dev_auth=True), ''),
                             (Settings(database_url=url + '_demo_snapshot', dev_auth=True), '안내')):
        with pytest.raises(BusinessError):
            check_demo(settings, notice)
