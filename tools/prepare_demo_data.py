"""Fill master data the company has not supplied with stated assumptions so the order → statement PDF chain
can be reviewed end to end (MIG-26). Demo/review databases only; never run against production data.

Orders are not edited. Only empty master fields are filled, and every write goes through the same
operations the screens use, so validation, approval and audit behave as in the app. The assumptions and
the result are recorded in a Note.

Dry-run by default: everything runs in one transaction that is rolled back.

    python tools/prepare_demo_data.py
    python tools/prepare_demo_data.py --apply --hold 2026-10-06:CUST --draft 2026-10-12:CUST

--hold   DATE:CUSTOMER_CODE  leave this shipped group without a statement (to generate live)
--draft  DATE:CUSTOMER_CODE  generate the statement but leave it waiting for approval (to approve live)
"""

import re
import sys
from decimal import ROUND_HALF_UP, Decimal
from statistics import median

from kkotsuni.app.errors import BusinessError
from kkotsuni.app.settings import Settings
from kkotsuni.db.connection import connect
from kkotsuni.services.operations import invoke

WEIGHT = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*(kg|g)\s*$", re.IGNORECASE)
# Printed on the statement until the company provides its registration details. Visibly not real.
SUPPLIER_PLACEHOLDER = {
    "supplier_biz_reg_no": "000-00-00000",
    "supplier_ceo": "(확인 필요)",
    "supplier_address": "강원특별자치도 평창군 (주소 확인 필요)",
    "supplier_biz_type": "제조업",
    "supplier_biz_item": "김치류",
    "supplier_phone": "033-000-0000",
}


DEMO_NOTICE = "시연용 가정값(제품 단가·과세구분, 공급자 정보)이 들어 있습니다. 금액은 실제 값이 아닙니다."


class Rollback(Exception):
    pass


def kilograms(spec):
    match = WEIGHT.match(spec or "")
    if not match:
        return None
    value = Decimal(match.group(1))
    return value / 1000 if match.group(2).lower() == "g" else value


def won(value):
    return f"{int(value):,}원"


def real_prices(db):
    """Median unit price per product, from order lines whose price came with the customer's file."""
    rows = db.q(
        """SELECT d.product_code,d.unit_price FROM order_dtl d JOIN order_hdr o USING(order_no)
           WHERE d.unit_price IS NOT NULL AND d.product_code IS NOT NULL AND o.status<>'CANCELLED'"""
    )
    by_product = {}
    for row in rows:
        by_product.setdefault(row["product_code"], []).append(row["unit_price"])
    return {code: Decimal(median(prices)) for code, prices in by_product.items()}


def fill_products(db, admin):
    products = db.q("SELECT * FROM product ORDER BY product_code")
    weights = {p["product_code"]: kilograms(p["spec"]) for p in products}
    real = real_prices(db)
    per_kg = [price / weights[code] for code, price in real.items() if weights.get(code)]
    if not per_kg:
        raise BusinessError("실제 단가가 있는 주문 품목이 없어 가정 단가를 계산할 수 없습니다")
    rate = Decimal(median(per_kg)).quantize(Decimal(1), ROUND_HALF_UP)
    filled, skipped = [], []
    for p in products:
        kg = weights[p["product_code"]]
        if kg is None:
            skipped.append(p)
            continue
        change, price_source = {}, None
        if p["tax_review_required"]:
            change["tax_type"] = "EXEMPT"
        if p["pack_size"] is None:
            change["pack_size"] = str(kg)
        if p["default_price"] is None:
            if p["product_code"] in real:
                price, price_source = real[p["product_code"]], "실제 주문 단가"
            else:
                price = (kg * rate / 100).quantize(Decimal(1), ROUND_HALF_UP) * 100
                price_source = "중량×kg당 가정 단가"
            change["default_price"] = str(price)
        if change:
            invoke(db, "PUT", f"/products/{p['product_code']}", change, user=admin)
            filled.append({**p, **change, "price_source": price_source})
    return rate, len(per_kg), filled, skipped


def fill_supplier(db, admin):
    current = invoke(db, "GET", "/settings/supplier", user=admin)
    change = {k: v for k, v in SUPPLIER_PLACEHOLDER.items() if not current.get(k)}
    if change:
        invoke(db, "PUT", "/settings/supplier", change, user=admin)
    return change


def make_invoices(db, admin, hold, draft):
    if db.one("SELECT count(*) AS n FROM invoice_hdr")["n"]:
        return None  # a previous run already produced statements; do not add a second set
    groups = db.q(
        """SELECT o.ship_due_date,o.customer_code,c.name,count(*) AS orders FROM order_hdr o
           JOIN customer c USING(customer_code) WHERE o.status='SHIPPED'
           GROUP BY 1,2,3 ORDER BY 1,2"""
    )
    done = []
    for group in groups:
        key = f"{group['ship_due_date']}:{group['customer_code']}"
        entry = {"date": group["ship_due_date"], "customer": group["name"], "orders": group["orders"]}
        if key in hold:
            done.append({**entry, "state": "미생성(시연에서 직접 생성)"})
            continue
        result = invoke(
            db,
            "POST",
            "/invoices/generate",
            {"invoice_date": str(group["ship_due_date"]), "customer_code": group["customer_code"]},
            user=admin,
        )
        total = 0
        for no in result["invoices"]:
            total += invoke(db, "GET", f"/invoices/{no}", user=admin)["total_amount"]
            if key not in draft:
                if invoke(db, "GET", f"/invoices/{no}/approval", user=admin)["required"]:
                    invoke(db, "POST", f"/invoices/{no}/approve", user=admin)
                invoke(db, "POST", f"/invoices/{no}/issue", user=admin)
        if result["invoices"]:
            numbers = result["invoices"]
            done.append(
                {
                    **entry,
                    "orders": group["orders"] - len(result["excludedOrders"]),
                    "invoice": numbers[0] if len(numbers) == 1 else f"{numbers[0]} ~ {numbers[-1]} ({len(numbers)}장)",
                    "total": total,
                    "state": "초안·승인 대기(시연에서 직접 승인·발행)" if key in draft else "승인·발행",
                }
            )
        for excluded in result["excludedOrders"]:
            done.append({**entry, "orders": 1, "state": f"제외: {excluded['order_no']} — {excluded['reason']}"})
    return done


def run(db, apply, hold=(), draft=()):
    admin = db.one("SELECT * FROM app_user WHERE role='ADMIN' ORDER BY (user_id='admin') DESC, created_at LIMIT 1")
    if not admin:
        raise BusinessError("ADMIN 사용자가 없어 실행할 수 없습니다")
    report = []
    try:
        with db.tx():
            rate, basis, filled, skipped = fill_products(db, admin)
            taxed = sum(1 for p in filled if "tax_type" in p)
            real = [p for p in filled if p["price_source"] == "실제 주문 단가"]
            assumed = [p for p in filled if p["price_source"] == "중량×kg당 가정 단가"]
            report.append(
                f"[제품 기준정보 가정] 과세구분 면세(EXEMPT) {taxed}개, 포장 입수 "
                f"{sum(1 for p in filled if 'pack_size' in p)}개, 기본 단가 {len(real) + len(assumed)}개"
                f"(실제 주문 단가 {len(real)}개, 중량×{won(rate)}/kg 가정 {len(assumed)}개)"
            )
            report.append(
                f"- kg당 {won(rate)}은 실제 단가가 있는 {basis}개 품목의 kg당 단가 중앙값. 가정 단가는 100원 단위 반올림"
            )
            if skipped:
                report.append(
                    f"- 규격에서 중량을 읽을 수 없어 채우지 않은 제품 {len(skipped)}개: "
                    + ", ".join(f"{p['product_code']} {p['name']}({p['spec'] or '규격 없음'})" for p in skipped)
                )
            supplier = fill_supplier(db, admin)
            report.append(
                "[공급자 정보 가정] "
                + (", ".join(f"{k}={v}" for k, v in supplier.items()) if supplier else "이미 입력되어 있어 바꾸지 않음")
            )
            invoices = make_invoices(db, admin, set(hold), set(draft))
            if invoices is None:
                report.append("[거래명세서] 이미 명세서가 있어 생성하지 않음")
            else:
                report.append("[거래명세서] 출고완료 수주를 출고일·거래처별로 처리. 택배 수주는 수주 1건당 명세서 1장(MIG-29)")
                for row in invoices:
                    report.append(
                        f"- {row['date']} {row['customer']} 수주 {row['orders']}건: {row['state']}"
                        + (f" · {row['invoice']} · 합계 {won(row['total'])}" if row.get("invoice") else "")
                    )
            used = db.q(
                """SELECT DISTINCT p.product_code,p.name,p.default_price FROM invoice_dtl d
                   JOIN product p USING(product_code) ORDER BY p.product_code"""
            )
            sources = {p["product_code"]: p["price_source"] for p in filled}
            if used:
                report.append("[명세서에 쓰인 제품의 기본 단가]")
                report += [
                    f"- {p['product_code']} {p['name']}: {won(p['default_price'])}"
                    f" ({sources.get(p['product_code']) or '기존 값'})"
                    for p in used
                    if p["default_price"] is not None
                ]
            states = db.q("SELECT status,count(*) AS n FROM order_hdr GROUP BY status ORDER BY status")
            report.append("[결과] 수주 " + ", ".join(f"{s['status']} {s['n']}" for s in states))
            body = (
                "현업 검토·시연을 위해 회사에서 아직 받지 못한 기준정보를 가정값으로 채우고, 주문→출고→거래명세서 PDF까지 "
                "진행함 (MIG-26). 아래 값은 실제 값이 아니므로 회사 확인 후 제품·설정 화면에서 바꿔야 함.\n"
                "가정: ① 중량 규격이 있는 제품은 모두 면세(EXEMPT) ② 포장 입수 = 규격 중량(kg) ③ 기본 단가는 실제 주문 "
                "단가가 있으면 그 값, 없으면 중량×kg당 가정 단가 ④ 공급자 등록번호·대표·주소·전화는 자리 표시 값.\n"
                "주문 품목의 단가·수량은 바꾸지 않았고, 단가가 없는 주문 줄은 제품 기본 단가로 계산됨.\n\n"
                + "\n".join(report)
            )
            if not apply:
                raise Rollback
            invoke(db, "POST", "/notes", {"title": "시연용 기준정보 가정값 입력과 거래명세서 발행", "body": body}, user=admin)
            invoke(db, "PUT", "/settings/demo-notice", {"demo_notice": DEMO_NOTICE}, user=admin)
    except Rollback:
        pass
    print("\n".join(report))
    print("\nAPPLIED" if apply else "\nDRY-RUN: nothing was changed. Re-run with --apply after taking a backup.")
    return report


def options(argv, name):
    return [argv[i + 1] for i, arg in enumerate(argv[:-1]) if arg == name]


if __name__ == "__main__":
    settings = Settings()
    with connect(settings.database_url, settings.db_schema) as db:
        run(db, "--apply" in sys.argv, options(sys.argv, "--hold"), options(sys.argv, "--draft"))
