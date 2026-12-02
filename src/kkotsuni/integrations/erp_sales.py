"""ERP 판매입력 upload sheet, laid out as the company's 「1.파일입력」 (참조_erp판매입력_엑셀업로드.xls, V1.0).

Rows 1-8 repeat the ERP header block; transactions start on row 9. Columns and the fixed codes
below are copied from 2번 케이렙업로드_종합.xlsx (K7·L7·R7·V7 and D9). Their meaning in the ERP is
not documented in the company files, so they are kept as found (MIG-30).
"""

from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

HEADERS = [
    "년월일\n(숫자 8자리)",
    "번호",
    "처리유형\n(상위)",
    "처리유형\n(하위)",
    "거래처코드\n(101 ~ 97999)",
    "거래처명\n(30자리)",
    "사업자등록번호\n(주민등록번호)",
    "부서/사원\n코드",
    "납기일자\n(8자리)",
    "비고(상단)",
    "분개",
    "자산",
    "품목코드",
    "품목명",
    "규격",
    "수량",
    "단가",
    "VAT",
    "공급가액",
    "세액",
    "합계금액",
    "창고",
    "프로젝트",
    "품목 비고\n(하단)",
    "금융기관\n(신용)",
    "납품처",
    "거래명세서비고\n(150자리)",
    "(세금)계산서비고\n(150자리)",
]
# Values found in the company workbook: C=K7, D=D9, L=L7, R=R7, V=V7.
FIXED = {"process_upper": 1, "process_lower": 3, "asset": 4, "vat": 1, "warehouse": 6}
FIRST_DATA_ROW = 9


def plain(value):
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value
    return int(number) if number == int(number) else number


def workbook(entries, supplier):
    """entries: one dict per transaction line (see services.erp.sales_entries)."""
    book = Workbook()
    sheet = book.active
    sheet.title = "1.파일입력"

    def put(row, col, value):
        cell = sheet.cell(row, col, value)
        if isinstance(value, str):
            cell.data_type = "s"  # user-controlled text is never a formula
        return cell

    put(1, 1, "판매입력 자료입력").font = Font(bold=True, size=14)
    put(1, 7, "V1.0")
    put(3, 1, " Ⅰ. 공급자 인적사항")
    put(4, 1, "①  회 사 명")
    put(4, 4, "②사업자등록번호")
    put(4, 7, "필수입력\n항목")
    put(5, 1, supplier.get("supplier_name") or "")
    put(5, 4, supplier.get("supplier_biz_reg_no") or "")
    put(7, 1, " Ⅱ. 거래내역")
    for col, header in enumerate(HEADERS, 1):
        cell = put(8, col, header)
        cell.font = Font(bold=True)
        cell.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
    for offset, e in enumerate(entries):
        row = FIRST_DATA_ROW + offset
        values = {
            1: int(e["date"].strftime("%Y%m%d")),
            2: e["number"],
            3: FIXED["process_upper"],
            4: FIXED["process_lower"],
            5: e["erp_customer_code"],
            6: e["customer_name"],
            12: FIXED["asset"],
            13: e["erp_item_code"],
            14: e["item_name"],
            15: e["spec"] or None,
            16: plain(e["quantity"]),
            17: plain(e["unit_price"]),
            18: FIXED["vat"],
            19: plain(e["supply_amount"]),
            20: plain(e["tax_amount"]) or None,
            21: plain(e["supply_amount"] + e["tax_amount"]),
            22: FIXED["warehouse"],
            24: e["line_note"] or None,
        }
        for col, value in values.items():
            if value is not None:
                put(row, col, value)
    widths = {"A": 12, "B": 6, "E": 12, "F": 20, "M": 18, "N": 36, "P": 8, "Q": 10, "S": 12, "U": 12, "X": 14}
    for col, width in widths.items():
        sheet.column_dimensions[col].width = width
    sheet.row_dimensions[8].height = 32
    out = BytesIO()
    book.save(out)
    return out.getvalue()
