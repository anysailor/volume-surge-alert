# KRX 거래량 급증 알림

평일 15:50(KST)에 코스피·코스닥 중 시가총액 1,000억원 이상이면서
당일 거래량이 직전 5거래일 평균의 2배 이상인 종목을 골라 `results/latest.json`에 저장합니다.
이 결과를 Claude 예약 작업이 읽어서 Claude 앱 알림으로 보냅니다.

## 설치 (한 번만)

1. GitHub에서 새 저장소를 **Public**으로 만듭니다 (예: `volume-surge-alert`).
   - Public이면 Claude가 GitHub 연결 없이도 결과 파일을 읽을 수 있습니다.
   - 저장소에는 시세 결과만 올라가고, KRX 계정은 아래 Secrets에 암호화되어 저장됩니다.
2. 이 폴더의 파일을 전부 업로드합니다 (`.github/workflows/volume-surge.yml` 경로 유지).
3. 저장소 Settings → Secrets and variables → Actions → New repository secret
   - `KRX_ID`: KRX 정보데이터시스템(data.krx.co.kr) 회원 아이디
   - `KRX_PW`: 비밀번호
4. Actions 탭 → "KRX volume surge scan" → Run workflow
   - `target_date`에 최근 거래일(예: 20261209)을 넣어 테스트합니다.
   - 성공하면 `results/latest.json`이 생깁니다.
5. 저장소 주소를 Claude에게 알려주면 Claude 알림 예약 작업을 연결합니다.

## 조건 바꾸기

`volume-surge.yml`의 Run scanner 단계 `env`에 추가합니다.
- `SURGE_RATIO`: 배수 (기본 2.0)
- `MIN_MCAP`: 최소 시가총액, 원 단위 (기본 100000000000)
- `LOOKBACK_DAYS`: 평균 기간, 거래일 (기본 5)
