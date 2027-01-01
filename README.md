# VIBE-FASHION

Python 3.15와 Flask로 만든 데모 패션 쇼핑몰입니다. 상품과 주문은 Supabase에서 관리합니다.

## 실행 방법 (Windows)

프로젝트 폴더에서 다음 명령을 실행하세요.

```powershell
py -3.15 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python run.py
```

설치 후 Windows에서는 프로젝트 폴더의 `run.bat`을 실행할 수 있습니다. 서버가 시작되면 브라우저에서 http://localhost:5000 을 자동으로 엽니다.

### Windows 실행 파일(EXE) 만들기

Python 3.15와 인터넷 연결이 가능한 Windows PC에서 프로젝트 폴더의 `build_exe.bat`을 실행하세요. 필요한 패키지를 설치한 뒤 `dist\VibeFashion.exe`를 생성합니다. 첫 빌드에는 시간이 걸릴 수 있습니다.

실행 파일을 배포할 때는 `dist` 폴더에 `.env` 파일을 직접 만들고, 최소한 `SUPABASE_URL`과 `SUPABASE_PUBLISHABLE_KEY`를 설정하세요. 인증·결제 기능에 필요한 설정은 위 실행 안내를 참고하세요. `.env`는 EXE에 포함되지 않으며, 실행 파일은 EXE와 같은 폴더의 `.env`를 읽습니다. 비밀값이 들어간 `.env`를 다른 사람에게 전달하거나 저장소에 올리지 마세요.

`VibeFashion.exe`를 실행하면 기본 브라우저에서 http://localhost:8080 을 엽니다. 서버 창을 닫으면 앱이 종료됩니다. 빌드 PC와 대상 PC의 Windows 아키텍처가 호환되어야 하며, 상품·Bootstrap·이미지를 불러오려면 인터넷 연결이 필요합니다.

프로젝트 폴더의 `.env`에 `SUPABASE_URL`과 `SUPABASE_PUBLISHABLE_KEY`를 설정하세요. Supabase의 `products` 테이블에 대한 공개 조회 권한이 필요합니다. 상품 상세 페이지의 옵션 선택에는 `product_options` 테이블의 `color`, `size`, `stock`, `additional_price` 컬럼에 대한 공개 조회 권한도 필요합니다. 상품, Bootstrap과 이미지를 불러오려면 PC가 인터넷에 연결되어 있어야 합니다.

이메일 인증을 사용하려면 Supabase Auth의 Site URL을 `http://localhost:5000`으로 설정하고, Redirect URLs 허용 목록에 `http://localhost:5000/auth/confirm`과 `http://localhost:5000/auth/reset-password`를 추가하세요. 다른 주소로 앱에 접속한다면 `SITE_URL` 환경 변수도 그 주소에 맞춰 설정해야 합니다. Supabase의 가입 확인 메일 템플릿 링크는 아래와 같이 OTP 해시를 앱으로 전달해야 합니다.

```text
{{ .SiteURL }}/auth/confirm?token_hash={{ .TokenHash }}&type=email
```

카카오 로그인은 Supabase Auth를 통해 처리합니다. Supabase 대시보드의 Auth > Sign In / Providers에서 Kakao를 활성화하고 `.env`에 있는 `KAKAO_REST_API_KEY`와 `KAKAO_CLIENT_SECRET` 값을 각각 Client ID와 Client Secret으로 입력하세요. 이 값들은 Flask 앱이 직접 사용하지 않으며 브라우저에 노출하면 안 됩니다.

카카오 개발자 콘솔에서 카카오 로그인을 활성화하고 Redirect URI로 `https://<프로젝트 참조>.supabase.co/auth/v1/callback`을 등록하세요. 기존 `KAKAO_REDIRECT_URI` 값이 다르면 카카오 콘솔의 등록값을 Supabase 콜백으로 변경해야 합니다. Supabase Auth의 Redirect URLs 허용 목록에는 `SITE_URL`에 해당하는 앱 주소의 `/auth/callback`을 추가하세요. 예를 들어 `SITE_URL=http://localhost:8080`이면 `http://localhost:8080/auth/callback`입니다. 실제 접속 주소와 `SITE_URL`은 일치해야 합니다.

Microsoft 로그인도 Supabase Auth를 사용합니다. Microsoft Entra 앱 등록에서 원하는 계정 유형을 선택하고 웹 Redirect URI에 `https://<프로젝트 참조>.supabase.co/auth/v1/callback`을 등록하세요. Supabase Auth의 Azure(Microsoft) 제공자를 활성화하고 앱의 Client ID와 Client Secret **값**을 설정하세요. 비밀키는 Flask 코드나 브라우저에 넣지 않습니다. Supabase Redirect URLs에는 카카오와 공통으로 앱의 `/auth/callback`을 등록하세요. 개인 계정 전용 앱은 Supabase Azure Tenant URL을 `https://login.microsoftonline.com/consumers`로 설정해야 합니다. 이메일 검증과 계정 유형별 자세한 설정은 [Supabase 안내](https://supabase.com/docs/guides/auth/social-sign-in/auth-azure)를 참조하세요.

`GET /auth/logout`은 Supabase 기본 설정에 따라 모든 기기의 세션을 로그아웃합니다. 주소를 열거나 링크 미리보기가 요청해도 로그아웃될 수 있으므로 일반 화면의 로그아웃 버튼은 현재 세션만 종료하는 POST를 사용합니다. 두 방식 모두 로컬 서버 세션을 삭제하고 로그인 화면으로 이동합니다.

Azure App Service에서는 Configuration의 애플리케이션 설정에 `SITE_URL`을 배포된 HTTPS 주소로 지정하고, Supabase Site URL과 Redirect URLs에도 같은 호스트의 인증 경로를 등록하세요. Supabase Auth의 SMTP 설정에는 실제 메일 제공자가 안내한 SMTP 호스트와 인증 정보를 입력해야 합니다. 예시용 `smtp.host.com`은 실제 SMTP 서버 주소가 아닙니다.

Flask 세션에는 Supabase 토큰이 포함되므로, `SESSION_FILE_DIR`을 소스 코드 폴더 밖의 접근 제한된 저장소로 지정하세요. 로컬 기본값은 사용자 홈 폴더의 `.vibe_fashion/sessions`이며 Azure App Service에서는 지속 저장소 아래 경로(예: `/home/vibe_fashion/sessions`)를 설정해야 합니다. 파일시스템 세션은 인스턴스 간 공유되지 않으므로 여러 인스턴스로 확장하기 전에 공유 세션 저장소로의 전환을 검토하세요.

로그인 토큰과 만료 시간은 서버 세션에만 저장하며 브라우저에는 HttpOnly, SameSite=Lax 세션 식별자 쿠키만 전달합니다. `SITE_URL`이 HTTPS이면 Secure도 적용됩니다. 인증된 요청에는 사용자 JWT와 publishable key를 사용하는 독립적인 Supabase 클라이언트를 준비하고, 만료가 임박하면 refresh token을 갱신합니다. 갱신에 실패하면 서버 세션을 삭제하고 재로그인을 안내합니다. 파일 저장소에는 토큰이 암호화되지 않은 채 저장되므로 운영체제의 접근 권한과 백업을 보호하세요. 특히 Windows에서는 세션 디렉터리와 파일의 ACL을 앱 실행 계정으로 제한해야 합니다.

마이페이지는 요청별 `g.supabase`로 로그인 사용자의 `profiles` 행을 조회하므로 해당 사용자의 조회를 허용하는 RLS 정책이 필요합니다. 이름·전화번호 수정 폼은 표시만 하며 저장 기능은 아직 없습니다. 주문 내역 탭은 로그인 사용자의 `orders`를 최신순으로 조회하고 `order_items`를 아코디언으로 표시합니다. 일시는 한국 시간입니다. 환불 탭은 `refunds`를 주문번호와 함께 최신순으로 조회해 신청일·환불 금액·처리 상태를 표시합니다. 로그인 사용자의 장바구니 추가·조회·삭제는 사용자 JWT로 `carts` 테이블을 사용합니다. `profile_id`, `product_id`, `option_id`, `quantity` 컬럼과 `(profile_id, option_id)` 고유 제약 조건, 사용자별 SELECT·INSERT·UPDATE·DELETE RLS 정책이 필요합니다. `POST /order/create`는 사용자 JWT로 본인 장바구니의 현재 상품·옵션을 확인한 뒤 `orders`와 `order_items`에 주문 및 가격 스냅샷을 저장합니다. 주문은 `pending`, 주문 금액은 기본값 0으로 생성된 후 서버가 금액을 검증하여 저장합니다. 배송 메모는 `orders.shipping_memo`에 저장합니다. 사용자별 주문 INSERT RLS 정책, 본인 주문에 연결된 주문 항목 INSERT RLS 정책, 두 테이블의 컬럼 INSERT 권한이 필요합니다. 주문 항목 저장에 실패하면 본인의 항목 없는 `pending` 주문만 삭제합니다. `shipping_memo` 컬럼과 INSERT 권한, 빈 주문 삭제 권한·정책은 [마이그레이션](./supabase/migrations/)에서 추가하며, 나머지 테이블과 RLS 정책은 이 저장소에서 생성하지 않습니다.

관리자로 로그인하면 마이페이지에서 관리자 계정 안내 팝업을 한 번 표시합니다. 이를 위해 로그인 사용자가 본인 `profiles.role`을 조회할 수 있어야 합니다.

`run.py`의 `GET /admin`은 로그인 사용자의 `profiles.role`이 `admin`일 때 관리자 대시보드를 표시합니다. 통계와 최근 주문은 사용자 JWT로 조회하므로 전체 수치를 보려면 관리자가 `orders`, `refunds`, `profiles` 전체를 SELECT할 수 있는 기존 RLS 정책과 컬럼 권한이 필요합니다. 권한이 없으면 조회 가능한 행만 집계되거나 오류가 표시됩니다. 일반 사용자가 자신의 `role`을 변경할 수 없도록 데이터베이스 권한과 정책을 설정해야 합니다. 신규 주문과 매출은 한국 시간 기준이며 매출은 지정된 결제 완료 상태의 주문을 결제일과 주문일 기준으로 각각 합산합니다. `GET /admin/products`는 관리자에게 조회 가능한 상품의 이름, 카테고리, 정가, 옵션별 재고와 활성상태를 표시합니다. 비활성 상품을 포함한 전체 목록과 재고에는 `products`, `categories`, `product_options`의 해당 행과 컬럼을 관리자가 조회할 수 있는 기존 RLS 정책과 권한이 필요합니다. 저장소의 공개 정책만 적용된 경우 비활성 상품과 그 옵션은 표시되지 않습니다. 상품 비활성화와 주문·환불 관리 메뉴는 준비 중입니다. `app:create_app()`을 직접 실행하는 경우에는 이 경로들이 등록되지 않습니다.

관리자 상품 등록은 [상품 등록 마이그레이션](./supabase/migrations/20261230171500_create_product_atomic.sql)의 `create_product_atomic` RPC를 사용자 JWT로 호출합니다. 함수는 RLS를 우회하지 않으며, 관리자에게 `profiles`, `categories`, `products` 조회에 필요한 기존 권한과 RLS 정책이 있어야 합니다. 마이그레이션은 `products`, `product_images`의 등록용 컬럼 INSERT 권한과 관리자 전용 INSERT RLS 정책을 추가합니다. 일반 사용자가 자신의 `role`을 변경할 수 없도록 유지하세요. 상품과 대표 이미지는 하나의 트랜잭션으로 저장하고 썸네일에도 이미지 URL을 사용합니다. 정가는 0보다 커야 하고 선택 판매가는 0 이상 정가 이하여야 합니다. 응답이 끊긴 경우 재시도하기 전에 목록에서 등록 여부를 확인하세요. 상품 옵션은 생성하지 않으므로 별도로 옵션이 준비되기 전에는 구매할 수 없습니다.

관리자 상품 수정에는 상품 등록 마이그레이션과 [상품 수정 마이그레이션](./supabase/migrations/20270101122000_admin_product_edit.sql)이 필요합니다. 사용자 JWT로 상품과 `product_images`의 대표 이미지를 수정하며 대표 이미지가 없으면 생성합니다. 쇼핑몰 표시를 위해 썸네일도 갱신합니다. 두 테이블의 변경은 별도 요청이므로 오류가 발생하면 일부만 저장되었을 수 있습니다. 안내에 따라 새로고침하여 확인해 주세요.

배송 완료된 본인 주문은 마이페이지의 환불 신청 모달에서 사유를 입력하고 예상 금액을 확인할 수 있습니다. 상품 금액은 주문 당시 단가와 수량을 기준으로 전액 계산하고, 상품불량·배송오류는 배송비도 포함합니다. 신청은 사용자 JWT로 생성하고, `refund_order_atomic` RPC가 소유권과 상태를 재검증하여 금액과 주문 상태를 한 트랜잭션에서 저장합니다. 이 기능은 [환불 마이그레이션](./supabase/migrations/20261229123000_add_atomic_refund.sql)과 본인 주문·환불 내역 조회 RLS 정책이 필요합니다. 마이그레이션은 `refunds`의 일반 사용자 UPDATE·DELETE 권한을 제거합니다. 적용 전 기존 `requested` 중복 주문이 있는지 확인해야 합니다. 처리 실패 후 재신청하면 기존 신청의 사유를 그대로 사용합니다. 실제 결제 취소나 송금은 수행하지 않습니다.

환불 마이그레이션을 부분 적용한 경우 같은 인덱스가 이미 있어도 다시 적용할 수 있습니다. 기존 인덱스가 주문별 `requested` 고유 인덱스가 아니면 오류로 중단하므로, 임의로 삭제하지 말고 정의를 확인하세요. SQL Editor에서 직접 적용한 경우 CLI 마이그레이션 이력은 별도로 맞춰야 합니다.

로그인 사용자는 장바구니에서 수량을 변경할 수 있습니다. `PATCH /cart/<cart_id>`에 정수 `quantity`를 JSON으로 전달하면 현재 상품 판매가와 옵션 추가금을 반영한 `subtotal`을 반환합니다. 재고가 부족하면 변경하지 않고 오류를 반환합니다.

로그인 사용자는 장바구니에서 삭제를 확인하면 `DELETE /cart/<cart_id>`를 통해 본인 항목을 삭제할 수 있습니다. 삭제 후에는 페이지를 새로고침하지 않고 남은 상품 금액과 수량을 갱신합니다.

장바구니의 상품 금액이 50,000원 미만이면 배송비 3,000원이 추가되며, 50,000원 이상이면 무료입니다. 품절되었거나 재고가 부족한 상품은 주문할 수 없습니다. `/order/checkout`에서 주문 상품과 금액을 확인하고 배송 정보를 입력한 뒤 `POST /order/create`로 주문을 생성합니다.

휴대폰 번호는 010·011을 선택하거나 기타 앞자리 숫자 3자리를 직접 입력하고, 뒷자리 숫자 8자리를 입력합니다.

### 토스페이먼츠 v2 카드 결제

[토스페이먼츠 API 개별 연동 키](https://developers.tosspayments.com/my/api-keys) 한 쌍을 다음 환경 변수에 설정하세요. `payment()`는 토스 문서에서 결제창(구버전)으로 분류되며, 주문서형·결제창형 키(`test_gck`/`test_gsk`)와 호환되지 않습니다.

```text
TOSSPAYMENTS_REAL_CLIENT_KEY=<test_ck_로 시작하는 클라이언트 키>
TOSSPAYMENTS_REAL_SECRET_KEY=<같은 쌍의 test_sk_로 시작하는 시크릿 키>
SITE_URL=http://127.0.0.1:8080
```

`SITE_URL`은 브라우저가 접속하는 주소와 일치해야 합니다. 시크릿 키는 서버에만 보관하세요. `live_ck_`/`live_sk_` 키를 설정하면 **실제 결제가 발생하므로** 운영 준비 전에는 테스트 키만 사용하세요.

주문 생성 시 사용자 JWT로 소유권·주문 항목·현재 판매가와 옵션 추가금·수량·재고를 검증합니다. 서버 전용 키로 배송비와 총액을 저장하고 결제창에서 다시 검증합니다. 0원 주문은 지원하지 않습니다. 승인 후에는 서버의 `complete_payment` RPC가 재고와 장바구니, `orders.payment_key`, `orders.paid_at` 및 상태를 원자적으로 처리해야 합니다. 이 RPC의 정의와 권한은 저장소에 없으므로 배포 전에 대상 DB에 별도로 준비해야 합니다.

승인 결과가 불명확하거나 RPC가 실패하면 토스에 결제 상태를 조회합니다. 복구가 필요하면 재결제하지 말고 주문번호와 서버 로그의 `결제 복구 필요` 항목 및 토스 조회 결과를 확인하세요. 복구 기록은 로그에만 남으며 웹훅 및 자동 재처리 작업은 제공되지 않습니다. 운영 전 로그 보존과 장애 복구 절차를 마련하세요. 테스트 결제라도 연결된 Supabase의 주문·재고·장바구니는 실제로 변경되므로 별도의 테스트 DB를 사용하세요.

이메일 인증 수단이 연결된 사용자는 마이페이지에서 현재 비밀번호를 확인한 후 새 비밀번호로 변경할 수 있습니다. 기존 로그인 세션에 인증 수단 정보가 없다면 다시 로그인해야 합니다. 비밀번호 조건은 회원가입과 동일하게 Supabase Auth 설정을 따릅니다. 변경은 사용자 인증 세션으로 처리하며 관리자 키를 사용하지 않습니다.

쇼핑몰을 실행할 때는 `tests/test_shop.py`가 아니라 `run.py`를 실행하세요. 테스트 파일은 아래 테스트 명령으로 실행합니다.

`.env`의 `SECRET_KEY`는 장바구니 세션에 사용됩니다. 비워두면 실행할 때마다 임시 키가 생성되어 재시작 시 장바구니가 초기화됩니다. 운영 환경이나 여러 프로세스에서 실행할 때는 충분히 긴 무작위 키를 반드시 공통으로 설정하고 HTTPS를 사용하세요. 예를 들어 `python -c "import secrets; print(secrets.token_hex(32))"`로 키를 생성할 수 있습니다. `.env`는 Git에 올리지 마세요.

Gunicorn은 Windows를 지원하지 않으며 Linux 등 지원 환경에서 `gunicorn "app:create_app()"`으로 실행할 수 있습니다. 이 앱은 데모이므로 운영용 결제 기능은 없습니다.

## 테스트

```powershell
python -m unittest discover -s tests
node --test tests\test_refund.js
node --test tests\test_admin_products.js
```