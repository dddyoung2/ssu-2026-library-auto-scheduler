from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
STATIC_DIR = Path(__file__).resolve().parent / "static"
USERS_CSV = DATA_DIR / "users.csv"
_ADMINS_CSV_ENV = os.getenv("ADMINS_CSV_PATH", "").strip()
_RENDER_ADMINS_SECRET = Path("/etc/secrets/admins.csv")
if _ADMINS_CSV_ENV:
    ADMINS_CSV = Path(_ADMINS_CSV_ENV)
elif _RENDER_ADMINS_SECRET.exists():
    ADMINS_CSV = _RENDER_ADMINS_SECRET
else:
    ADMINS_CSV = DATA_DIR / "admins.csv"

APP_TITLE = "도서관 근로학생 시간표 자동 생성기"
DAYS = ["월", "화", "수", "목", "금", "토"]
# 시간표 그리드는 근로 모드와 무관하게 09~21시(12칸: 9시 칸 ~ 20시 칸) × 월~토로 고정한다.
# 모드에 따라 운영하지 않는 칸은 closed(운영 안 함)로 강제한다. (docs/spec.md 4번)
HOURS = list(range(9, 21))

# 근로 모드(학기/방학)별 운영 칸. 값은 "그 시간부터 1시간" 칸의 시작 시각 목록이다.
TERM_MODE_SEMESTER = "semester"
TERM_MODE_VACATION = "vacation"
DEFAULT_TERM_MODE = TERM_MODE_SEMESTER
TERM_MODE_LABELS = {TERM_MODE_SEMESTER: "학기", TERM_MODE_VACATION: "방학"}
_WEEKDAYS = ["월", "화", "수", "목", "금"]
TERM_MODE_ACTIVE_HOURS: dict[str, dict[str, list[int]]] = {
    # 학기: 평일 09:00~21:00, 토요일 09:00~15:00
    TERM_MODE_SEMESTER: {**{day: list(range(9, 21)) for day in _WEEKDAYS}, "토": list(range(9, 15))},
    # 방학: 평일 10:00~20:00, 토요일 운영 안 함
    TERM_MODE_VACATION: {**{day: list(range(10, 20)) for day in _WEEKDAYS}, "토": []},
}
# 한국장학재단 국가근로장학금 규정: 방학 중 주 40시간. 방학 모드에서만 저장 시 하드 검증한다.
VACATION_MAX_WEEKLY_FIRST_CHOICE_HOURS = 40

# 관리자 초기화(docs/spec.md 5.8): 확인 문구와, 전체 초기화 전에 받은 백업이 유효한 시간.
RESET_KIND_SCHEDULES = "schedules"
RESET_KIND_ALL = "all"
RESET_CONFIRM_TEXTS = {RESET_KIND_SCHEDULES: "스케줄 초기화", RESET_KIND_ALL: "전체 초기화"}
RESET_KIND_LABELS = {RESET_KIND_SCHEDULES: "스케줄만 초기화", RESET_KIND_ALL: "학생+스케줄 초기화"}
RESET_BACKUP_VALID_MINUTES = 10

# 학생 입력 상태(docs/spec.md 3.2). 기간 날짜는 상태와 별개로 보관해, 잠금·상시 열림으로 바꿔도 지워지지 않는다.
ACCESS_MODE_ALWAYS = "always"
ACCESS_MODE_WINDOW = "window"
ACCESS_MODE_LOCKED = "locked"
ACCESS_MODE_LABELS = {ACCESS_MODE_ALWAYS: "상시 열림", ACCESS_MODE_WINDOW: "기간 지정", ACCESS_MODE_LOCKED: "잠금"}


def normalize_term_mode(mode: str | None) -> str:
    """저장된 적 없거나 알 수 없는 값이면 학기로 간주한다."""
    return mode if mode in TERM_MODE_ACTIVE_HOURS else DEFAULT_TERM_MODE


def active_hours(day: str, mode: str = DEFAULT_TERM_MODE) -> list[int]:
    """해당 근로 모드에서 그 요일에 운영하는 칸의 시작 시각 목록."""
    return list(TERM_MODE_ACTIVE_HOURS[normalize_term_mode(mode)].get(day, []))

STATUS_UNSELECTED = "unselected"
STATUS_FIRST = "first"
STATUS_SECOND = "second"
STATUS_THIRD = "third"
STATUS_IMPOSSIBLE = "impossible"
STATUS_CLASS = "class"
STATUS_CLOSED = "closed"

EDITABLE_STATUSES = {
    STATUS_UNSELECTED,
    STATUS_FIRST,
    STATUS_SECOND,
    STATUS_THIRD,
    STATUS_IMPOSSIBLE,
    STATUS_CLASS,
}
WORK_AVAILABLE_STATUSES = {STATUS_FIRST, STATUS_SECOND, STATUS_THIRD}
MAX_CONSECUTIVE_AVAILABLE = 4
# 1순위는 검증 없이 그대로 전체 시간표 초기 배정에 쓰이므로(demo_scheduler.generate_full_schedule),
# 하루 최대 근무 8시간 규정을 지키려면 저장 시점에 1순위 시간을 여기서 막아야 한다.
# 2·3순위는 스왑을 통해서만 배정되며, 그 시점의 8시간 체크(valid_after_swap)로 별도 보장된다.
MAX_DAILY_FIRST_CHOICE_HOURS = 8

# 근로유형별 월/주 권장 범위.
# 주 기준은 학교에서 월 최소·최대 시간을 4주로 나누어 시간표 작성 시 안내하는 값이며,
# 최종 제출을 차단하는 강제 조건이 아니라 경고 기준으로 사용한다.
WORK_TYPE_LIMITS = {
    "A": {"monthly_min": 56, "monthly_max": 80, "weekly_min": 14, "weekly_max": 20},
    "B": {"monthly_min": 28, "monthly_max": 40, "weekly_min": 7, "weekly_max": 10},
}

STATUS_META = {
    STATUS_UNSELECTED: {"label": "미선택", "tool": "선택 지우기", "color": "#E4E8EE", "text": "#526174"},
    STATUS_FIRST: {"label": "1순위", "tool": "1순위 희망", "color": "#D8F5E5", "text": "#146C3A"},
    STATUS_SECOND: {"label": "2순위", "tool": "2순위 가능", "color": "#D9E8FF", "text": "#1E56A8"},
    STATUS_THIRD: {"label": "3순위", "tool": "3순위 가능", "color": "#FFF0BF", "text": "#765500"},
    STATUS_IMPOSSIBLE: {"label": "불가능", "tool": "절대 불가능", "color": "#FFDCDC", "text": "#A12626"},
    STATUS_CLASS: {"label": "수업", "tool": "정규 수업", "color": "#566173", "text": "#FFFFFF"},
    STATUS_CLOSED: {"label": "운영 안 함", "tool": "운영 안 함", "color": "#2F3744", "text": "#D8DEE8"},
}

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if not DATABASE_URL:
    DATABASE_URL = f"sqlite:///{(DATA_DIR / 'app.db').as_posix()}"
elif DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg://", 1)
elif DATABASE_URL.startswith("postgresql://") and "+psycopg" not in DATABASE_URL:
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)

SESSION_SECRET = os.getenv("SESSION_SECRET", "local-development-secret-change-me")
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "false").lower() == "true"
# 40명 더미데이터 같은 점검용 도구. 누르면 활성 명단이 더미학생으로 바뀌므로 운영(Render)에서는 켜지 않는다.
ENABLE_TEST_TOOLS = os.getenv("ENABLE_TEST_TOOLS", "false").lower() == "true"
