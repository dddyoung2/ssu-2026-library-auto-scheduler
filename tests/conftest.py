"""pytest 공통 테스트 환경.

pytest는 테스트 파일을 불러오기 전에 이 파일을 먼저 실행한다. app 모듈은 불러오는 시점에
환경변수를 읽어 설정을 고정하므로, 테스트용 환경변수는 반드시 여기서(앱 import 전에) 지정한다.
테스트 파일을 새로 추가해도 이 설정이 똑같이 적용된다.
"""

import os
from pathlib import Path

# 실제 DB(로컬 data/app.db, .env의 DATABASE_URL)를 건드리지 않도록 메모리 SQLite만 쓴다.
# 테스트의 reset_db()는 테이블을 전부 지웠다가 다시 만든다.
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["SESSION_SECRET"] = "test-secret"

# 관리자 계정 격리: 로컬에 data/admins.csv(실제 관리자 계정, git 미추적)가 있으면
# 아래 테스트용 ADMIN_* 계정보다 우선 적용되어 관리자 로그인 테스트가 로컬에서만 실패한다.
# 존재하지 않는 경로를 지정해 항상 환경변수 fallback 계정만 쓰게 한다. (조회 순서는 app/config.py 참고)
os.environ["ADMINS_CSV_PATH"] = str(Path(__file__).resolve().parent / "__no_admins_for_tests__.csv")
os.environ["ADMIN_ID"] = "admin01"
os.environ["ADMIN_PASSWORD"] = "Admin1234!"
os.environ["ADMIN2_ID"] = "admin02"
os.environ["ADMIN2_PASSWORD"] = "Admin2345!"

# 더미데이터 생성 같은 테스트용 도구는 운영에서 꺼 두지만, 테스트는 이 도구로 명단을 만든다.
os.environ["ENABLE_TEST_TOOLS"] = "true"
