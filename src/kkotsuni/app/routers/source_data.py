from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from kkotsuni.app.dependencies import get_db
from kkotsuni.app.errors import BusinessError
from kkotsuni.app.http import check_csrf, saved
from kkotsuni.app.rbac import get_user, require_action
from kkotsuni.app.templating import render
from kkotsuni.db import repositories as repo
from kkotsuni.integrations import excel
from kkotsuni.services import shipping, source_data

router = APIRouter()
DB = Annotated[object, Depends(get_db)]


def account(request, db, role="ADMIN"):
    user = get_user(request, db)
    require_action(user, role)
    return user


@router.get("/source-data")
def index(request: Request, db: DB):
    user = account(request, db)
    return render(
        request,
        "source_data.html",
        {"title": "원본 자료 가져오기", "current_user": user, "files": source_data.summary(db)},
    )


@router.post("/source-data/upload")
@router.post("/api/source-data/upload")
async def upload(request: Request, db: DB):
    await run_in_threadpool(account, request, db)
    form = await request.form(max_files=1, max_fields=3, max_part_size=21 * 1024 * 1024)
    if not request.url.path.startswith("/api/"):
        check_csrf(request, form.get("_csrf"))
    file = form.get("file")
    if file is None or not hasattr(file, "read"):
        raise BusinessError("파일이 필요합니다")
    try:
        content = await file.read(20 * 1024 * 1024 + 1)
        result = await run_in_threadpool(source_data.ingest, db, content, file.filename or "")
    finally:
        await file.close()
    if request.url.path.startswith("/api/"):
        return JSONResponse(jsonable_encoder(result))
    return RedirectResponse(f"/source-data/{result['id']}", status_code=303)


@router.get("/api/source-data")
def summary(request: Request, db: DB):
    account(request, db)
    return source_data.summary(db)


REVIEW_PAGE = 20
# What each review reason needs from the person checking it (shown on the review list and the row screen).
GUIDES = [
    ("주문일 확인 필요", "원본에 주문일이 없습니다. 발주서·송장에서 확인한 날짜를 넣으세요."),
    ("출고예정일 확인 필요", "원본에 출고예정일이 없습니다. 실제 출고(예정)일을 넣으세요."),
    ("박스 수량", "택배 박스 수가 적혀 있습니다. 제품 수량을 확인해 넣고 수량 기준을 '제품'으로 바꾸세요."),
    ("복수 품목·세트", "한 행에 여러 제품이 적혀 있습니다. 제품 하나와 그 수량만 남겨 등록하고 나머지 제품은 주문 업로드로 추가하거나, 제품별로 나눈 원본을 다시 올리세요."),
    ("제품 수량 확인 필요", "수량이 1 이상의 정수가 아닙니다. 제품 수량을 숫자로 넣으세요."),
    ("거래처 확인 필요", "거래처명이 없습니다. 거래처 마스터의 이름과 같게 넣으세요."),
]


def guides(issue):
    return [text for token, text in GUIDES if token in (issue or "")]


@router.get("/source-data/review")
def review(request: Request, db: DB, page: int = 1, issue: str = ""):
    """Every row still waiting for a person, across files (MIG-28)."""
    user = account(request, db)
    rows = db.q(
        """SELECT r.id,r.file_id,f.filename,r.sheet,r.row_number,r.kind,r.issue,
                  r.payload->>'customer_name' AS customer_name,r.payload->>'raw_product_name' AS raw_product_name,
                  r.payload->>'quantity' AS quantity,r.payload->>'quantity_kind' AS quantity_kind
           FROM source_record r JOIN source_file f ON f.id=r.file_id
           WHERE r.status='검토 필요' AND r.kind<>'품목' ORDER BY r.issue,r.id"""
    )
    counts = {}
    for row in rows:
        for token in filter(None, (t.strip() for t in (row["issue"] or "사유 없음").split(";"))):
            counts[token] = counts.get(token, 0) + 1
    shown = [r for r in rows if not issue or issue in (r["issue"] or "사유 없음")]
    pages = max((len(shown) + REVIEW_PAGE - 1) // REVIEW_PAGE, 1)
    page = min(max(page, 1), pages)
    return render(
        request,
        "source_data.html",
        {
            "title": "원본 자료 검토 대기",
            "current_user": user,
            "current_path": "/source-data",
            "reviews": shown[(page - 1) * REVIEW_PAGE : page * REVIEW_PAGE],
            "review_total": len(shown),
            "review_all": len(rows),
            "issue_counts": sorted(counts.items(), key=lambda item: -item[1]),
            "issue": issue,
            "page": page,
            "pages": pages,
            "guide_for": guides,
        },
    )


@router.get("/source-data/{ident}/original")
def original(ident: int, request: Request, db: DB):
    account(request, db)
    row = repo.require(db, "source_file", "id", ident)
    return Response(
        bytes(row["content"]),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(row['filename'])}",
            "Cache-Control": "no-store",
        },
    )


@router.get("/source-data/{ident}")
def detail(ident: int, request: Request, db: DB, page: int = 1, status: str = ""):
    user = account(request, db)
    file = db.one("SELECT id,filename,kind FROM source_file WHERE id=%s", (ident,))
    if not file:
        raise BusinessError("자료를 찾을 수 없습니다", 404)
    page = max(page, 1)
    records = db.q(
        """SELECT * FROM source_record WHERE file_id=%s AND (%s='' OR status=%s)
      ORDER BY id LIMIT 100 OFFSET %s""",
        (ident, status, status, (page - 1) * 100),
    )
    return render(
        request,
        "source_data.html",
        {
            "title": file["filename"],
            "current_user": user,
            "file": file,
            "records": records,
            "page": page,
            "status": status,
        },
    )


@router.get("/source-data/rows/{ident}/edit")
def edit(ident: int, request: Request, db: DB):
    user = account(request, db)
    row = repo.require(db, "source_record", "id", ident)
    return render(
        request,
        "source_data.html",
        {"title": "원본 행 확인", "current_user": user, "current_path": "/source-data", "record": row, "guides": guides(row["issue"])},
    )


@router.post("/source-data/rows/{ident}/edit")
async def save(ident: int, request: Request, db: DB):
    await run_in_threadpool(account, request, db)
    form = await request.form()
    check_csrf(request, form.get("_csrf"))
    from psycopg.types.json import Jsonb

    def update():
        with db.tx():
            db.lock("source:import")
            row = repo.require(db, "source_record", "id", ident, lock=True)
            if row["status"] != "검토 필요" or row["kind"] == "품목":
                raise BusinessError("검토 중인 업무자료만 보완할 수 있습니다", 409)
            v = dict(row["payload"])
            for name in (
                "customer_name",
                "order_date",
                "ship_due_date",
                "quantity",
                "quantity_kind",
                "raw_product_name",
            ):
                if name in form:
                    v[name] = str(form[name]).strip()
            db.x("UPDATE source_record SET payload=%s WHERE id=%s", (Jsonb(v), ident))
            row["payload"] = v
            source_data.apply_record(db, row)
            db.x(
                "INSERT INTO audit_log(entity_type,entity_id,action,user_id) VALUES ('SOURCE_RECORD',%s,'REVIEW',%s)",
                (str(ident), get_user(request, db)["user_id"]),
            )
            return db.one("SELECT status,issue,order_no FROM source_record WHERE id=%s", (ident,))

    after = await run_in_threadpool(update)
    if after["status"] == "검토 필요":
        # Still not registrable: stay on the row and say what remains.
        return saved(request, f"/source-data/rows/{ident}/edit", "아직 등록되지 않았습니다: " + (after["issue"] or "확인 필요"))
    return saved(
        request,
        "/source-data/review",
        f"수주 {after['order_no']}(으)로 등록했습니다." if after["status"] == "등록" else f"처리했습니다: {after['status']}",
    )


@router.post("/source-data/rows/{ident}/close")
async def close(ident: int, request: Request, db: DB):
    """End the review of a row that will not become an order; the row and its reason are kept."""
    await run_in_threadpool(account, request, db)
    form = await request.form()
    check_csrf(request, form.get("_csrf"))
    reason = str(form.get("reason") or "").strip()
    if not reason or len(reason) > 200:
        raise BusinessError("검토 종료 사유를 200자 이내로 입력하세요")

    def update():
        with db.tx():
            db.lock("source:import")
            row = repo.require(db, "source_record", "id", ident, lock=True)
            if row["status"] != "검토 필요" or row["kind"] == "품목":
                raise BusinessError("검토 중인 업무자료만 종료할 수 있습니다", 409)
            db.x("UPDATE source_record SET status='범위 제외',issue=%s WHERE id=%s", ("검토 종료: " + reason, ident))
            db.x(
                "INSERT INTO audit_log(entity_type,entity_id,action,user_id,detail) VALUES ('SOURCE_RECORD',%s,'REVIEW_CLOSE',%s,%s)",
                (str(ident), get_user(request, db)["user_id"], reason),
            )

    await run_in_threadpool(update)
    return saved(request, "/source-data/review", "검토를 종료했습니다. 행은 '범위 제외'로 남습니다.")


@router.get("/source-data/{ident}/postal.xlsx")
def postal(ident: int, request: Request, db: DB):
    account(request, db)
    rows = db.q(
        "SELECT payload FROM source_record WHERE file_id=%s AND kind IN ('수주','송장') AND status<>'중복' ORDER BY id",
        (ident,),
    )
    keys = [
        "customer_name",
        "tracking_no",
        "ship_due_date",
        "receiver_name",
        "receiver_phone",
        "phone2",
        "delivery_address",
        "raw_product_name",
        "quantity",
        "spec",
        "note",
        "box_code",
        "postal_code",
        "freight",
    ]
    headers = [
        "업체",
        "운송장번호",
        "날짜",
        "이름",
        "핸드폰",
        "연락처2",
        "주 소2",
        "품명",
        "수량",
        "규격",
        "배송메세지",
        "박스코드",
        "우편번호",
        "운임비",
        "비고",
    ]
    values = [
        [r["payload"].get(k, "") for k in keys]
        + [f"수량 기준: {r['payload'].get('quantity_kind', '제품')} / 원본 확인용"]
        for r in rows
    ]
    return Response(
        excel.workbook(headers, values, "우체국"),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="postal-{ident}.xlsx"'},
    )


@router.get("/ship-orders/{no}/request-form")
def request_form(no: str, request: Request, db: DB):
    user = account(request, db, "VIEWER")
    return render(
        request,
        "shipping_request.html",
        {"title": "출고 요청서", "current_user": user, "print_mode": True, "document": shipping.get(db, no)},
    )


@router.get("/ship-orders/{no}/request-form.pdf")
def request_pdf(no: str, request: Request, db: DB):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from kkotsuni.integrations.shipping_forms import request_pdf as build

    user = account(request, db, "VIEWER")
    written_on = datetime.now(ZoneInfo("Asia/Seoul")).date().isoformat()
    return Response(
        build(shipping.get(db, no), user["name"], written_on),
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(no + '-출고요청서.pdf')}"},
    )


@router.get("/ship-orders/{no}/request-form.xlsx")
def request_excel(no: str, request: Request, db: DB):
    from kkotsuni.integrations.shipping_forms import request_workbook

    user = account(request, db, "VIEWER")
    return Response(
        request_workbook(shipping.get(db, no), user["name"]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(no + '-출고요청서.xlsx')}"},
    )
