# 우리집 레시피

엄마가 자주 보시는 요리 유튜버 채널의 영상을 자동으로 분석해서 레시피로 정리해주는 로컬 웹앱.

- YouTube 영상 → Gemini API로 재료/조리법 추출
- 채널별로 정리되는 간단한 웹페이지
- 엄마가 잘못 인식된 부분을 직접 수정 가능

## 처음 설치

### 1. 가상환경 + 패키지 설치

PowerShell:

```powershell
cd d:\이상민\recipe
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Gemini API 키 설정

[aistudio.google.com](https://aistudio.google.com/apikey)에서 키 발급 (무료 티어 사용 가능).

`.env.example`을 `.env`로 복사하고 키 입력:

```
GEMINI_API_KEY=AIzaSy...
GEMINI_MODEL=gemini-2.5-flash
FLASK_SECRET_KEY=아무 랜덤 문자열
```

## 사용법

### 채널 등록

```powershell
python add_channel.py "https://www.youtube.com/@어남선생"
python add_channel.py "https://www.youtube.com/@김진순점심시간"
```

확인:

```powershell
python add_channel.py --list
```

삭제 (id로):

```powershell
python add_channel.py --remove 1
```

### 영상 분석 (수집)

등록된 모든 채널의 신규 영상을 가져와서 Gemini로 분석:

```powershell
python ingest.py
```

특정 채널만:

```powershell
python ingest.py --channel 1
```

특정 영상 1개만 (--channel 함께 지정):

```powershell
python ingest.py --channel 1 --url "https://www.youtube.com/watch?v=..."
```

이전에 실패한 영상 재시도:

```powershell
python ingest.py --retry
```

대상만 미리보기 (실제 호출 안 함):

```powershell
python ingest.py --dry-run
```

### 웹페이지 띄우기

```powershell
python app.py
```

브라우저에서 [http://localhost:5000](http://localhost:5000) 열면 됩니다.
같은 WiFi에 있는 엄마 폰에서 보려면 내 PC의 로컬 IP를 확인해서 `http://192.168.x.x:5000` 으로 접속.

## 동작 방식

```
[채널 등록]
   ↓ (channel_id 추출)
[RSS 피드 https://www.youtube.com/feeds/videos.xml?channel_id=UCxxx]
   ↓ (신규 video 감지)
[Gemini API: 영상 + 프롬프트 → JSON]
   ↓ (재료/조리법/팁 구조화)
[SQLite 저장]
   ↓
[Flask 웹 UI: 열람 + 수정]
```

YouTube Data API는 사용하지 않습니다 (RSS 피드만 사용 → API 키 불필요).
영상 분석은 YouTube URL을 Gemini에 직접 전달 (다운로드 불필요).

## 비용 안내

- Gemini API 무료 티어: 하루 YouTube 영상 약 8시간 분량까지 무료
- `gemini-2.5-flash`는 빠르고 저렴
- 어머니 채널 2~3개 정도면 거의 항상 무료 티어 안에서 처리됩니다

## 파일 구조

```
recipe/
├── app.py                # Flask 웹 서버
├── ingest.py             # 영상 수집 + Gemini 분석
├── add_channel.py        # 채널 등록 CLI
├── db.py                 # SQLite 스키마/쿼리
├── gemini_client.py      # Gemini 호출 + 스키마
├── youtube_client.py     # 채널 ID 추출 + RSS 파서
├── templates/            # HTML
├── static/style.css      # 스타일
├── data/recipes.db       # SQLite (자동 생성)
└── .env                  # API 키 (직접 작성)
```

## 자주 하는 작업

**새 영상이 올라왔을 때**: `python ingest.py` 한 줄.

**자동화하고 싶을 때**: Windows 작업 스케줄러로 매일 아침 `python ingest.py` 실행 등록.

**잘못 인식된 레시피 수정**: 웹페이지에서 해당 레시피 → "✎ 수정하기" 버튼.

**레시피 영상이 아닌 게 잘못 등록된 경우**: 자동으로 `not_recipe` 상태가 되어 목록에서 안 보입니다. 그래도 보이면 상세 페이지 하단의 "레시피 삭제" 버튼.

---

## PythonAnywhere에 배포하기 (무료)

어머니께서 외부에서도 접속하실 수 있도록 배포합니다.

### 1. 계정 생성
[pythonanywhere.com](https://www.pythonanywhere.com)에서 무료(Beginner) 계정 만듭니다. 신용카드 X. 도메인은 `<username>.pythonanywhere.com`이 됩니다.

### 2. 코드 업로드 (Bash 콘솔에서)

PythonAnywhere 대시보드 상단 "Consoles" → "Bash" 새 콘솔 열고:

```bash
# (선택) Github에 먼저 올리셨다면:
git clone https://github.com/<your>/<repo>.git recipe

# Github 없이 진행하려면 zip 업로드 가능 (Files 탭에서)
```

### 3. 가상환경 + 의존성

```bash
cd ~/recipe
python3.10 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

> PythonAnywhere에 Python 3.10이 가장 잘 맞습니다 (3.13은 무료 티어 미지원).
> `requirements.txt`의 모든 패키지는 화이트리스트에 있어 정상 설치됩니다.

### 4. 환경변수 + 데이터 폴더

```bash
mkdir -p ~/recipe/data
cat > ~/recipe/.env <<'EOF'
GEMINI_API_KEY=발급받은_Gemini_키
GEMINI_MODEL=gemini-2.5-flash
FLASK_SECRET_KEY=아무거나_랜덤
DB_PATH=/home/<username>/recipe/data/recipes.db

# PA 무료 티어는 youtube.com이 화이트리스트 밖이라
# YouTube Data API를 통해 googleapis.com으로 우회 필수
YOUTUBE_API_KEY=발급받은_YouTube_키
EOF
```

#### YouTube Data API 키 발급 (PA 배포 시 필수)

1. [Google Cloud Console](https://console.cloud.google.com/apis/credentials) 접속
2. 프로젝트 선택 (Gemini용 프로젝트와 같아도 OK)
3. "사용자 인증 정보 만들기" → "API 키"
4. 생성된 키를 `YOUTUBE_API_KEY`로 사용
5. [YouTube Data API v3 활성화](https://console.cloud.google.com/apis/library/youtube.googleapis.com) — "사용 설정" 클릭

비용: 무료 (일 10,000 unit. 영상 1개 정보 조회 = 1 unit. 충분히 여유로움).

### 5. 웹앱 등록

대시보드 → "Web" 탭 → "Add a new web app" →
- Manual configuration
- Python 3.10

생성된 후 "Code:" 섹션의 WSGI configuration file 경로를 클릭해서 편집:

```python
import os, sys
from dotenv import load_dotenv

PROJECT_HOME = '/home/<username>/recipe'
if PROJECT_HOME not in sys.path:
    sys.path.insert(0, PROJECT_HOME)

load_dotenv(os.path.join(PROJECT_HOME, '.env'))

from wsgi import application
```

### 6. Virtualenv 지정

같은 Web 탭에서 "Virtualenv" 입력란에:
```
/home/<username>/recipe/.venv
```

### 7. 정적 파일 매핑

"Static files" 섹션에서 추가:
- URL: `/static/`
- Directory: `/home/<username>/recipe/static`

### 8. 첫 실행

대시보드 위쪽 초록색 "Reload" 버튼 클릭. 그 다음 `<username>.pythonanywhere.com` 접속.

### 9. 데이터 마이그레이션 (선택)

로컬에서 분석한 레시피를 그대로 가져가려면 PC에서 PA로 SQLite 파일 업로드:

```powershell
# 로컬 PC (PowerShell)
# Files 탭에서 data/recipes.db 업로드
# 또는 Bash 콘솔에서 git push 후 PA에서 pull
```

업로드 후 PA Bash:
```bash
mv ~/recipes.db ~/recipe/data/recipes.db
```

### 사용 흐름 (배포 후)

- **어머니**: `<username>.pythonanywhere.com` 폰 즐겨찾기. 레시피 보기·수정.
- **본인**: 새 채널/영상은 우상단 "+ 추가"에서 URL 붙여넣기. 분석은 "분석" 탭의 "▶ 자동 분석 시작" 버튼.

### 무료 티어 한계 안내

| 항목 | 한도 | 우리 앱 영향 |
|------|------|-------------|
| CPU 초/일 | 100초 | 페이지 보기는 거의 안 씀, ingest 한 번에 영상당 ~3초 CPU. 하루 30개까지 여유. |
| 디스크 | 512 MB | 레시피 1000개 분량 충분 |
| 외부 네트워크 | 화이트리스트 | YouTube + Gemini API 모두 허용됨 |
| 커스텀 도메인 | 유료($5/월) | `*.pythonanywhere.com` 무료 도메인으로 충분 |

CPU 한도 초과 시 다음날 자정(UTC)에 리셋. 대량 ingest는 천천히 분산해 돌리시면 됩니다.
