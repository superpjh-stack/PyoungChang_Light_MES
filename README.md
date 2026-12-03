# 평창꽃순이 경량 MES

주문 내역서 → 출고 지시서 → 출고 실적 → 거래명세서 → ERP Import 파일을 연결하는 시스템입니다.
`develop`의 가이드에 맞춰 **Python 3.12 · uv · FastAPI · Jinja2 · PostgreSQL 17**로 이관했습니다.
React·Express 실행 없이 서버가 화면과 JSON API를 제공합니다.

## 로컬 실행

PostgreSQL에 비어 있는 `kkotsuni_db`를 준비한 뒤 실행합니다. 기존 SQLite 파일은 자동으로 읽거나 변경하지 않습니다.

```sh
make setup
export KKOTSUNI_DATABASE_URL='postgresql://USER:PASSWORD@127.0.0.1:5432/kkotsuni_db'
export KKOTSUNI_SECRET_KEY='replace-with-a-random-session-secret'
# 기존 계정 선택 방식으로 로컬 업무를 검증할 때만 설정
export KKOTSUNI_DEV_AUTH=true
make db-migrate
make run
```

접속: http://127.0.0.1:8000 · API 문서: `/docs` · 상태: `/api/health`.
환경변수는 프로세스에 전달해야 합니다. `.env`를 사용할 경우 `uv run --env-file .env ...`로 실행합니다.
`make db-migrate`는 버전별 스키마만 적용하며 데이터를 초기화하거나 시드를 넣지 않습니다.
최초 사용자·거래처·제품은 관리자가 각 화면에서 등록합니다. 개발 모드에서 사용자 관리로 ADMIN/OPERATOR를 등록하고 공통 계정 선택으로 작업자를 고릅니다.

운영 모드(`KKOTSUNI_DEV_AUTH=false`)에서는 로그인 후 업무 화면과 API에 접근할 수 있습니다. 비밀번호는 PBKDF2-SHA256 해시로 저장하며, 세션은 8시간 후 만료되고 로그아웃하면 즉시 폐기됩니다. 로그인 실패 5회 시 해당 계정/IP를 15분간 제한합니다. 사용자 관리는 ADMIN만 접근하며, 사용자 화면에서 비밀번호 등록·재설정, 역할 변경, 사용 중지를 합니다. 각 사용자는 상단 [비밀번호 변경]에서 본인 비밀번호를 바꿉니다. VIEWER는 조회 전용이고, 명세서 발행·ERP 작업은 OPERATOR 이상, 명세서 승인과 거래처·제품(납품처·단가 포함) 등록·수정은 ADMIN입니다. 메뉴는 역할에 따라 보입니다.

스키마 적용 후 서버 콘솔에서 최초 관리자 계정을 등록합니다(이후 계정은 사용자 화면에서 등록). 비밀번호는 대화형 입력으로만 받으며 소스·명령 인자에 저장하지 않습니다. 동일 사용자 ID는 덮어쓰지 않습니다.

```sh
uv run python tools/create_user.py --username admin --name 관리자 --role ADMIN
# Docker: docker compose run --rm app python tools/create_user.py --username admin --name 관리자 --role ADMIN
```

API 쓰기 요청에는 로그인 세션 쿠키와 화면의 `_csrf` 값을 `X-CSRF-Token` 헤더로 함께 전달해야 합니다. `/login`, 정적 파일, `/api/health`만 로그인 없이 접근할 수 있습니다. 외부 운영은 HTTPS 프록시와 `KKOTSUNI_SECURE_COOKIE=true`를 사용하세요. 운영 배포(8514 포트)는 2026-11-13부터 nginx 게이트웨이가 HTTPS로 받아 앱에 전달하며, 같은 포트의 HTTP 요청은 HTTPS로 넘깁니다. 게이트웨이 구성은 서버의 릴리스 폴더에만 있고 저장소에는 없습니다.

개발용 `KKOTSUNI_DEV_AUTH=true`는 격리된 로컬 테스트에만 사용합니다. 이 모드는 로그인 접근 제한을 우회하며 기존 헤더 기반 테스트 호환성을 유지합니다.

거래명세서는 상세·인쇄 화면의 [PDF 다운로드]로 A4 PDF를 받을 수 있습니다. 출고요청서(택배취합) 양식도 출고지시 상세의 [출고요청서 PDF]로 받습니다. 공급자란(등록번호·대표·주소 등)은 ADMIN이 설정 화면의 "거래명세서 공급자 정보"에 입력한 값이 찍힙니다. PDF 변환에는 Pango가 필요합니다. Docker 이미지에는 포함돼 있고, macOS 개발 환경은 `brew install pango`와 한글 글꼴(나눔고딕 등)이 있어야 합니다.

메뉴 맨 아래 Note는 작업 기록을 남기는 화면입니다(예: 제품 매핑을 일괄 확정한 내역과 보류 사유). OPERATOR 이상이 쓸 수 있고 수정·삭제는 없습니다.

## Docker 실행

```sh
cp .env.example .env
# .env에서 DB 비밀번호와 세션 키를 교체합니다.
# 로컬 시연에는 KKOTSUNI_DEV_AUTH=true를 명시합니다.
docker compose up -d db
docker compose build app
docker compose run --rm app python tools/db_migrate.py
docker compose up -d app
```

localhost:8000만 공개합니다. PostgreSQL은 전용 볼륨 `kkotsuni_postgres`를 사용하며 기존 `mes_data` SQLite 볼륨과 분리됩니다. DB 준비 명령을 앱 시작 시 자동 실행하지 않습니다. 실제 운영 배포는 수행하지 않았습니다.

## 샘플 삭제와 원본 자료 연계

`tools/curate_real_data.py`는 원본 자료 근거가 없는 샘플 수주·출고·명세서와 그 마스터를 지우고, 검토 행을 현재 규칙으로 다시 처리한 뒤 송장번호가 있는 수주를 출고완료까지 연결합니다. 기본은 dry-run(실행 후 되돌림)이고 `--apply`를 붙여야 반영됩니다. 삭제는 되돌릴 수 없으니 먼저 DB를 백업하세요.

`tools/prepare_demo_data.py`는 현업 검토·시연용 DB에서 회사가 아직 주지 않은 제품 과세구분·포장 입수·기본 단가와 공급자 정보를 가정값으로 채우고 출고완료 수주의 거래명세서를 승인·발행합니다. 기본은 dry-run이고 `--apply`로 반영하며, `--hold 날짜:거래처코드`(명세서 미생성으로 남김)와 `--draft 날짜:거래처코드`(초안으로 남김)로 시연에서 직접 해 볼 묶음을 남길 수 있습니다. 가정 내용은 Note에 기록됩니다. 가정값은 실제 값이 아니므로 운영 데이터에는 실행하지 마세요.

`tools/demo_snapshot.py save --apply`는 시연 DB의 지금 상태를 `<DB명>_demo_snapshot`으로 저장하고, `restore --apply`는 그 상태로 되돌립니다(저장 이후 입력한 내용은 사라집니다). 기본은 dry-run이고, `KKOTSUNI_DEV_AUTH=true`이면서 시연용 안내가 켜진 DB에서만 동작합니다. 실행 전에 앱 서버를 멈추세요.

## 발주·출고 업무 양식 (MIG-30)

원본 자료 가져오기는 1번 공통 발주서(업체명·출고일·수취인·전화번호 2개·주소·품명·수량·배송메세지)를 읽습니다. 출고 관리에서 출고일로 조회하면 그날 출고지시된 택배 수주를 우체국 송장출력 양식(14열)으로 내려받을 수 있고, 같은 수취인의 소포장 제품은 '+'로 묶고 제품 마스터에서 "단독 포장"으로 표시한 제품(예: 절임배추 20kg)은 1개당 1장으로 나눕니다. 운송장번호를 채운 그 파일을 다시 올리면 수주에 송장번호가 연결됩니다. 그 뒤 같은 화면의 [송장 회신 Excel · 거래처명]으로 거래처마다 1번 발주서 양식에 송장번호를 채운 회신 파일을 받습니다(decisions MIG-32). 거래명세서 목록에서 거래일을 조회하면 [일 마감 ERP 파일 일괄 생성] 뒤에 ERP 판매입력(「1.파일입력」) Excel을 받을 수 있습니다. 합배송 기준과 ERP 고정 코드는 회사 예시 파일에서 읽은 가정입니다(decisions MIG-30). 새 열·테이블은 `make db-migrate`(추가만 함)로 반영합니다.

`tools/apply_current_forms.py "<현행자료/종합 폴더>"`는 회사의 현행 양식(2번 케이렙업로드_종합, 4·5번 택배취합)을 3번 「종합 가공방식」 순서로 적용합니다: ERP 거래처코드·단가·택배 품명·단독 포장·별칭 → 「2.발주서」 수주 등록 → 확정 → 출고지시, 그리고 결과를 5번과 「1.파일입력」에 대조합니다. 기본은 dry-run이고 `--apply`로 반영하며, 결과는 Note에 남습니다(decisions MIG-31).

설정 화면의 [기준정보 양식 일괄 등록]은 요청 데이터 양식(xlsx)의 M1·M3·M4·M5·M6 시트를 읽습니다. 처리 방식을 "미리보기만"으로 두면 건수와 오류 행만 보여 주고 아무것도 바꾸지 않습니다. 같은 화면의 [ERP Import 파일 양식 저장]에서 열 순서·헤더·인코딩·날짜 형식을 바꿀 수 있고, 비우면 기본 양식입니다. 원본 자료 가져오기의 [검토 대기 행 모아 보기]는 수주로 등록되지 못한 행을 사유별로 보여 줍니다.

화면 상단과 거래명세서 PDF의 시연용 안내 문구는 ADMIN이 설정 화면에서 바꾸거나 비워서 끕니다. 주문 관리의 [접수 수주 일괄 확정]은 제품 매핑이 끝난 접수 수주를 한 번에 확정하고, 확정하지 못한 수주는 사유와 함께 보여 줍니다.

## 기존 데이터 이관

[이관 실행 안내](docs/refactoring/migration-runbook.md)를 먼저 확인하세요.

```sh
# 읽기 전용 사전 검사 — 기본값, DB 쓰기 없음
uv run python tools/migrate_sqlite.py /path/to/source.sqlite3
# 별도 빈 PostgreSQL 대상에만 실제 복사
uv run python tools/migrate_sqlite.py /path/to/source.sqlite3 --apply
```

원본을 읽기 전용으로 열며 날짜·수치·참조 무결성을 검사합니다. 복사 후 행 해시·건수·금액·상태를 비교하고 채번/identity를 이어갑니다. 재실행은 거부하며 실패 시 복사를 롤백합니다. 실데이터 이관은 자동 실행하지 않았습니다.

## 검증

```sh
export KKOTSUNI_TEST_DATABASE_URL='postgresql://TEST_USER:TEST_PASSWORD@127.0.0.1:5432/kkotsuni_test'
make gate
# 실제 브라우저 검증: 전용 DB에 임시 스키마를 생성하고 종료 시 정리
uv run playwright install chromium
uv run python -m tools.browser_smoke
```

테스트는 임의 이름의 격리 PostgreSQL 스키마를 생성·삭제합니다. 반드시 전용 테스트 DB를 지정해야 합니다. 테스트 DB가 없으면 SQLite로 대체하거나 성공으로 처리하지 않습니다.
브라우저 검증 산출물은 Git에 포함되지 않는 `artifacts/browser/`에 저장됩니다.

- [전환 설계](docs/refactoring/2026-10-31-fastapi-migration-design.md)
- [검증 결과·제약](docs/refactoring/verification.md)
- [API 계약](contracts/api-contract.json), [화면 매핑](contracts/screen-map.md)
- [기존 테스트 대응](contracts/test-coverage.md), [이관 결정](decisions.md)
- [원 기획서](docs/기획서_원문.md), [원 요구사항](docs/요구사항정의서_원문.md)

## 소스 구조

`src/kkotsuni/app`은 HTTP·권한·공통 렌더·화면, `services`는 업무 규칙과 공통 작업 등록부,
`db`는 DB 연결·저장소·스키마, `integrations`는 Excel 파일 처리입니다.
API와 화면 폼은 같은 트랜잭션 업무 서비스를 호출합니다.

`server/`, `client/` 및 기존 미커밋 변경은 비교와 복구를 위해 보존했습니다.
기존 앱은 `npm run dev`, 기존 컨테이너는 `docker compose -f docker-compose.legacy.yml ...`로 실행할 수 있습니다.
새 Docker 실행과 기존 배포 전환은 별개입니다.

가이드의 제조 AI 플랫폼 47개 화면·발효 ML·RAG는 정본 자료와 구현이 없는 별도 범위입니다.
이번 작업은 현재 경량 MES의 이관이며 해당 제조 AI 기능이 완성됐다는 의미가 아닙니다.
