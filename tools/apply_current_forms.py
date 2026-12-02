"""Apply the company's current order/shipping workbooks (현행자료/종합 1~5번) to the MES (MIG-31).

Follows 3번 「종합 가공방식」: 발주서 → 수주 → 확정 → 출고지시 → 우체국 양식(합배송), and checks the result
against 5번 (송장출력 양식) and 「1.파일입력」 (ERP 판매입력). Masters come from 「4.참조」 (ERP codes,
prices, parcel names, aliases); products packed alone come from comparing 4번 with 5번.

Dry-run by default: everything runs in one transaction that is rolled back. Take a backup before --apply.

    python tools/apply_current_forms.py "<현행자료/종합 폴더>"
    python tools/apply_current_forms.py "<현행자료/종합 폴더>" --apply
"""

import sys
import unicodedata
from pathlib import Path

from kkotsuni.app.errors import BusinessError
from kkotsuni.app.settings import Settings
from kkotsuni.db.connection import connect
from kkotsuni.services.current_forms import apply as apply_forms
from kkotsuni.services.operations import invoke

FILES = {"2": "2. 케이렙업로드_종합.xlsx", "4": "4. 택배취합_양식", "5": "5. 택배취합_양식"}


class Rollback(Exception):
    pass


def find(folder):
    files = {}
    for number, prefix in FILES.items():
        found = sorted(
            p for p in Path(folder).glob("*.xlsx")
            if (name := unicodedata.normalize("NFC", p.name)).startswith(prefix)
            and (number != "4" or "합배송" not in name) and (number != "5" or "합배송" in name)
        )
        if not found:
            raise BusinessError(f"{prefix}… 파일을 찾지 못했습니다: {folder}")
        files[number] = found[0].read_bytes()
    return files


def run(db, folder, apply):
    admin = db.one("SELECT * FROM app_user WHERE role='ADMIN' ORDER BY (user_id='admin') DESC, created_at LIMIT 1")
    if not admin:
        raise BusinessError("ADMIN 사용자가 없어 실행할 수 없습니다")
    report = []
    try:
        with db.tx():
            report = apply_forms(db, find(folder), admin)
            if not apply:
                raise Rollback
            invoke(db, "POST", "/notes", {"title": "현행 발주·출고 양식 데이터 적용 (MIG-31)",
                                          "body": "현행자료/종합 1~5번 파일을 3번 가공방식 순서로 적용함.\n\n" + "\n".join(report)},
                   user=admin)
    except Rollback:
        pass
    print("\n".join(report))
    print("\nAPPLIED" if apply else "\nDRY-RUN: nothing was changed. Re-run with --apply after taking a backup.")
    return report


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) != 1:
        raise SystemExit(__doc__)
    with connect(Settings().database_url) as conn:
        run(conn, args[0], "--apply" in sys.argv)
