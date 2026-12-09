import io

# 테스트용 환경변수(메모리 DB, 관리자 계정 격리)는 tests/conftest.py에서 앱 import 전에 지정한다.
from fastapi.testclient import TestClient
from app.database import Base, engine, sync_students
from app.main import app


def reset_db():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)


def build_schedule():
    from app.validators import default_schedule
    return default_schedule()


def login_admin(client, user_id="admin01", password="Admin1234!"):
    response = client.post("/login/admin", data={"user_id": user_id, "password": password}, follow_redirects=False)
    assert response.status_code == 303


def seed_student(name="테스트학생", student_no="20260001", work_type="A"):
    sync_students([
        {"name": name, "student_no": student_no, "work_type": work_type, "active": "1"}
    ])


def test_initial_database_has_no_student_login_and_second_admin_works():
    reset_db()
    with TestClient(app) as client:
        response = client.post("/login/student", data={"name": "아무학생", "student_no": "20260000"}, follow_redirects=False)
        assert response.status_code == 401
        assert "등록된 근로학생 명단이 없습니다" in response.text
        login_admin(client, "admin02", "Admin2345!")


def test_admin_can_add_edit_and_deactivate_student():
    reset_db()
    with TestClient(app) as client:
        login_admin(client)
        created = client.post(
            "/api/admin/students",
            json={"name": "김학생", "student_no": "20260001", "work_type": "", "active": True},
        )
        assert created.status_code == 200
        student_id = created.json()["student_id"]

        client.post("/logout")
        login = client.post("/login/student", data={"name": "김학생", "student_no": "20260001"}, follow_redirects=False)
        assert login.status_code == 303
        client.post("/logout")

        login_admin(client)
        edited = client.put(
            f"/api/admin/students/{student_id}",
            json={"name": "김수정", "student_no": "20260099", "work_type": "B", "active": False},
        )
        assert edited.status_code == 200
        client.post("/logout")
        blocked = client.post("/login/student", data={"name": "김수정", "student_no": "20260099"}, follow_redirects=False)
        assert blocked.status_code == 401


def test_csv_merge_and_sync_modes():
    reset_db()
    with TestClient(app) as client:
        login_admin(client)
        merge_csv = "name,student_no,work_type,active\n학생A,20260001,A,1\n학생B,20260002,B,1\n"
        response = client.post(
            "/api/admin/import-users",
            data={"mode": "merge"},
            files={"file": ("students.csv", merge_csv.encode("utf-8"), "text/csv")},
        )
        assert response.status_code == 200
        assert response.json()["count"] == 2

        sync_csv = "name,student_no,work_type,active\n학생A수정,20260001,A,1\n"
        response = client.post(
            "/api/admin/import-users",
            data={"mode": "sync"},
            files={"file": ("students.csv", sync_csv.encode("utf-8"), "text/csv")},
        )
        assert response.status_code == 200
        students = client.get("/api/admin/students").json()["students"]
        assert len(students) == 2
        assert next(item for item in students if item["student_no"] == "20260001")["active"] is True
        assert next(item for item in students if item["student_no"] == "20260002")["active"] is False


def test_student_weekly_warning_and_save():
    reset_db()
    with TestClient(app) as client:
        seed_student("테스트학생", "20260001", "A")
        response = client.post("/login/student", data={"name": "테스트학생", "student_no": "20260001"}, follow_redirects=False)
        assert response.status_code == 303
        schedule = build_schedule()
        for hour in range(9, 13):
            schedule["월"][str(hour)] = "first"
        saved = client.put("/api/me/schedule", json={"schedule": schedule, "state": "submitted"})
        assert saved.status_code == 200
        assert saved.json()["state"] == "submitted"
        assert saved.json()["warnings"]
        assert "월 최소 근로시간 56시간" in saved.json()["warnings"][0]


def test_reject_five_consecutive():
    reset_db()
    with TestClient(app) as client:
        seed_student("테스트학생", "20260001", "A")
        client.post("/login/student", data={"name": "테스트학생", "student_no": "20260001"})
        schedule = build_schedule()
        for hour in range(9, 14):
            schedule["월"][str(hour)] = "second"
        response = client.put("/api/me/schedule", json={"schedule": schedule, "state": "draft"})
        assert response.status_code == 422
        assert "최대 연속 근로" in response.json()["detail"]


def test_full_schedule_is_blocked_until_all_active_students_submit():
    reset_db()
    with TestClient(app) as client:
        login_admin(client)
        client.post("/api/admin/students", json={"name": "학생A", "student_no": "20260001", "work_type": "A", "active": True})
        client.post("/api/admin/students", json={"name": "학생B", "student_no": "20260002", "work_type": "B", "active": True})
        assert client.put("/api/admin/student-access", json={"access_mode": "locked"}).status_code == 200
        response = client.post("/api/admin/demo/generate-full", json={"min_staff": 1})
        assert response.status_code == 422
        assert "전원 최종 제출" in response.json()["detail"]


def test_dummy_full_schedule_preserves_first_choice_targets_and_desk_settings():
    reset_db()
    with TestClient(app) as client:
        login_admin(client)
        generated = client.post("/api/admin/demo/generate-students")
        assert generated.status_code == 200
        assert generated.json()["count"] == 40

        students = client.get("/api/admin/students").json()["students"]
        assert students[0]["name"].startswith("더미학생")
        assert all(not item["student_no"].startswith("2022") for item in students)

        assert client.put("/api/admin/student-access", json={"access_mode": "locked"}).status_code == 200
        full_response = client.post("/api/admin/demo/generate-full", json={"min_staff": 5})
        assert full_response.status_code == 200, full_response.text
        full_run = full_response.json()["run"]
        assert full_run["summary"]["full_min_staff"] >= 5
        assert all(item["target_hours"] == item["full_hours"] for item in full_run["student_summary"])

        desk_response = client.post(
            "/api/admin/demo/generate-desk",
            json={
                "weekly_max_a": 8,
                "weekly_max_b": 4,
                "daily_max": 2,
                "two_person_slots": ["월:19", "월:20", "금:19", "금:20"],
            },
        )
        assert desk_response.status_code == 200, desk_response.text
        run = desk_response.json()["run"]
        assert run["summary"]["desk_settings"]["weekly_max_a"] == 8
        assert run["summary"]["desk_settings"]["weekly_max_b"] == 4
        by_type = {item["student_no"]: item for item in run["student_summary"]}
        assert all(item["desk_hours"] <= (8 if item["work_type"] == "A" else 4) for item in by_type.values())
        assert len(run["desk_schedule"]["월"]["19"]) <= 2
        assert len(run["desk_schedule"]["월"]["20"]) <= 2
        # 학기 근로 마감이 21시로 바뀌어 기존 21시 칸(21~22시)은 그리드에서 제거됐다.
        assert "21" not in run["desk_schedule"]["월"]

        excel = client.get("/api/admin/demo/export.xlsx")
        assert excel.status_code == 200
        assert len(excel.content) > 1000
        disposition = excel.headers["content-disposition"]
        assert "lissurary-schedule-" in disposition and "demo" not in disposition


def test_admin_page_has_no_submission_csv_button_and_empty_message_has_no_active_word():
    reset_db()
    with TestClient(app) as client:
        login_admin(client)
        page = client.get('/admin')
        assert page.status_code == 200
        assert '제출파일 CSV 다운로드' not in page.text
        js = open('app/static/admin.js', encoding='utf-8').read()
        assert '등록된 근로학생이 없습니다.' in js
        assert '등록된 활성 근로학생이 없습니다.' not in js


def test_admin_credentials_csv_has_two_default_accounts():
    from app.admin_auth import load_admin_credentials
    credentials = dict(load_admin_credentials())
    assert credentials.get('admin01') == 'Admin1234!'
    assert credentials.get('admin02') == 'Admin2345!'


def test_student_access_window_locks_login_outside_period_and_allows_inside_period():
    reset_db()
    with TestClient(app) as client:
        seed_student("기간학생", "20260111", "A")
        login_admin(client)
        future = client.put(
            "/api/admin/student-access",
            json={"start_at": "2099-01-01T09:00", "end_at": "2099-01-02T23:59"},
        )
        assert future.status_code == 200
        assert future.json()["is_open"] is False
        client.post("/logout")
        blocked = client.post("/login/student", data={"name": "기간학생", "student_no": "20260111"}, follow_redirects=False)
        assert blocked.status_code == 423
        assert "입력은" in blocked.text

        login_admin(client)
        cleared = client.delete("/api/admin/student-access")
        assert cleared.status_code == 200
        assert cleared.json()["is_open"] is True
        client.post("/logout")
        allowed = client.post("/login/student", data={"name": "기간학생", "student_no": "20260111"}, follow_redirects=False)
        assert allowed.status_code == 303


def test_admin_can_view_schedule_anytime_but_edit_only_when_student_access_locked():
    reset_db()
    with TestClient(app) as client:
        seed_student("수정학생", "20260222", "A")
        client.post("/login/student", data={"name": "수정학생", "student_no": "20260222"})
        schedule = build_schedule()
        schedule["월"]["9"] = "first"
        saved = client.put("/api/me/schedule", json={"schedule": schedule, "state": "submitted"})
        assert saved.status_code == 200
        client.post("/logout")

        login_admin(client)
        students = client.get("/api/admin/students").json()["students"]
        student_id = next(item["id"] for item in students if item["student_no"] == "20260222")
        viewed = client.get(f"/api/admin/students/{student_id}/schedule")
        assert viewed.status_code == 200
        assert viewed.json()["schedule"]["월"]["9"] == "first"

        edited_schedule = viewed.json()["schedule"]
        edited_schedule["월"]["9"] = "second"
        blocked = client.put(
            f"/api/admin/students/{student_id}/schedule",
            json={"schedule": edited_schedule, "state": "submitted"},
        )
        assert blocked.status_code == 409

        locked = client.post("/api/admin/student-access/lock")
        assert locked.status_code == 200
        assert locked.json()["is_open"] is False
        edited = client.put(
            f"/api/admin/students/{student_id}/schedule",
            json={"schedule": edited_schedule, "state": "submitted"},
        )
        assert edited.status_code == 200
        assert edited.json()["schedule"]["월"]["9"] == "second"
        assert edited.json()["edited_by"] == "admin01"

        reread = client.get(f"/api/admin/students/{student_id}/schedule")
        assert reread.json()["schedule"]["월"]["9"] == "second"


def test_admin_schedule_popup_and_access_controls_exist_in_admin_page():
    reset_db()
    with TestClient(app) as client:
        login_admin(client)
        page = client.get("/admin")
        assert page.status_code == 200
        assert "학생 시간표 작성 가능 기간" in page.text
        assert "studentScheduleModal" in page.text
        assert "관리자 수정 저장" in page.text
        assert "시간표</th>" in page.text


def test_health_without_db_does_not_touch_database(monkeypatch):
    def fail_if_called():
        raise AssertionError("기본 /health는 DB를 조회하면 안 됩니다")

    monkeypatch.setattr("app.main.ping_database", fail_if_called)
    with TestClient(app) as client:
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
        assert client.head("/health").status_code == 200


def test_health_db_ping_runs_select_on_database():
    reset_db()
    with TestClient(app) as client:
        response = client.get("/health?db=1")
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "db": "ok"}
        assert client.head("/health?db=1").status_code == 200


def test_health_db_ping_returns_503_without_leaking_error(monkeypatch):
    def broken_ping():
        raise RuntimeError("connection refused: postgresql://user:secret@db.example:5432")

    monkeypatch.setattr("app.main.ping_database", broken_ping)
    with TestClient(app) as client:
        response = client.get("/health?db=1")
        assert response.status_code == 503
        assert response.json() == {"status": "error", "db": "error"}
        assert "secret" not in response.text


# ---- 2차 MVP: 근로 모드(학기/방학) ----

PAST_WINDOW = {"start_at": "2020-01-01T09:00", "end_at": "2020-01-02T09:00"}


def switch_term_mode(client, mode):
    """입력을 잠근 뒤 확인까지 거쳐 근로 모드를 바꾼다(지난 기간을 저장해 저장 후에도 입력은 닫힌 상태)."""
    assert client.post("/api/admin/student-access/lock").status_code == 200
    response = client.put(
        "/api/admin/student-access",
        json={**PAST_WINDOW, "term_mode": mode, "confirm_mode_change": True},
    )
    assert response.status_code == 200, response.text
    return response.json()


def vacation_full_week_schedule():
    """방학 평일 10~19시 칸에서 연속 4시간 + 쉬는 1칸 + 연속 4시간 = 하루 8시간 × 5일 = 주 40시간."""
    from app.validators import default_schedule
    schedule = default_schedule("vacation")
    for day in ["월", "화", "수", "목", "금"]:
        for hour in [10, 11, 12, 13, 15, 16, 17, 18]:
            schedule[day][str(hour)] = "first"
    return schedule


def test_semester_is_default_and_grid_is_fixed_12_slots():
    reset_db()
    from app.validators import default_schedule
    schedule = default_schedule()
    assert list(schedule["월"].keys()) == [str(hour) for hour in range(9, 21)]
    assert all(schedule["월"][str(hour)] == "unselected" for hour in range(9, 21))
    assert all(schedule["토"][str(hour)] == "unselected" for hour in range(9, 15))
    assert all(schedule["토"][str(hour)] == "closed" for hour in range(15, 21))
    with TestClient(app) as client:
        login_admin(client)
        status = client.get("/api/admin/student-access").json()
        assert status["term_mode"] == "semester"
        assert status["term_mode_label"] == "학기"
        assert status["schedule_count"] == 0


def test_vacation_grid_closes_off_hours_and_saturday():
    from app.validators import default_schedule, normalize_schedule
    schedule = default_schedule("vacation")
    assert list(schedule["월"].keys()) == [str(hour) for hour in range(9, 21)]
    assert schedule["월"]["9"] == "closed" and schedule["월"]["20"] == "closed"
    assert all(schedule["금"][str(hour)] == "unselected" for hour in range(10, 20))
    assert set(schedule["토"].values()) == {"closed"}
    # 운영하지 않는 칸에 보낸 값은 closed로 강제되고, 예전 21시 칸 값은 버려진다.
    raw = {"월": {"9": "first", "10": "first", "21": "first"}, "토": {"9": "first"}}
    normalized = normalize_schedule(raw, "vacation")
    assert normalized["월"]["9"] == "closed"
    assert normalized["월"]["10"] == "first"
    assert "21" not in normalized["월"]
    assert normalized["토"]["9"] == "closed"


def test_mode_change_requires_locked_input_and_confirmation_then_clears_only_schedules():
    reset_db()
    seed_student()
    with TestClient(app) as client:
        # 입력기간 미설정 = 상시 열림 상태에서 학생이 스케줄을 저장한다.
        login = client.post("/login/student", data={"name": "테스트학생", "student_no": "20260001"}, follow_redirects=False)
        assert login.status_code == 303
        schedule = build_schedule()
        schedule["월"]["10"] = "first"
        assert client.put("/api/me/schedule", json={"schedule": schedule, "state": "draft"}).status_code == 200
        client.post("/logout")

        login_admin(client)
        # 지금 열려 있고 저장 후에도 열려 있으면(상시 열림 유지) 모드를 바꿀 수 없다.
        opened = client.put("/api/admin/student-access", json={"access_mode": "always", "term_mode": "vacation", "confirm_mode_change": True})
        assert opened.status_code == 409
        assert client.get("/api/admin/student-access").json()["term_mode"] == "semester"

        # 잠근 뒤에도 확인 없이 바꾸면 초기화될 건수를 안내하고 거부한다.
        assert client.post("/api/admin/student-access/lock").status_code == 200
        assert client.get("/api/admin/student-access").json()["schedule_count"] == 1
        unconfirmed = client.put("/api/admin/student-access", json={**PAST_WINDOW, "term_mode": "vacation"})
        assert unconfirmed.status_code == 409
        assert "학기 → 방학으로" in unconfirmed.json()["detail"]
        assert "1건" in unconfirmed.json()["detail"]

        confirmed = client.put("/api/admin/student-access", json={**PAST_WINDOW, "term_mode": "vacation", "confirm_mode_change": True})
        assert confirmed.status_code == 200, confirmed.text
        body = confirmed.json()
        assert body["mode_changed"] is True
        assert body["cleared_schedule_count"] == 1
        assert body["term_mode"] == "vacation"
        assert body["term_mode_changed_at"]
        assert body["is_open"] is False

        # 스케줄은 초기화되고, 명단과 변경 이력은 남는다.
        students = client.get("/api/admin/students").json()["students"]
        assert len(students) == 1
        record = client.get(f"/api/admin/students/{students[0]['id']}/schedule").json()
        assert record["state"] == "not_started"
        assert record["schedule"]["월"]["9"] == "closed"
        from app.database import ScheduleAudit, ScheduleRevision, SessionLocal
        from sqlalchemy import func, select
        with SessionLocal() as session:
            assert session.scalar(select(func.count()).select_from(ScheduleRevision)) == 1
            assert session.scalar(select(func.count()).select_from(ScheduleAudit)) == 1

        # 같은 모드로 다시 저장하면(또는 모드를 생략하면) 기간만 저장되고 아무것도 초기화하지 않는다.
        same = client.put("/api/admin/student-access", json={**PAST_WINDOW, "term_mode": "vacation"})
        assert same.status_code == 200
        assert same.json()["mode_changed"] is False
        omitted = client.put("/api/admin/student-access", json=PAST_WINDOW)
        assert omitted.status_code == 200
        assert omitted.json()["term_mode"] == "vacation"


def test_vacation_validation_allows_40_hours_and_blocks_over_the_weekly_limit(monkeypatch):
    from app.validators import validate_schedule
    schedule = vacation_full_week_schedule()
    # 하루 8시간 × 평일 5일 = 40시간은 허용된다.
    assert validate_schedule(schedule, "vacation")["월"]["10"] == "first"
    # 현재 운영 칸에서는 하루 8시간 제한 때문에 40시간을 넘길 수 없지만, 주 40시간 검증 자체가 동작하는지 확인한다.
    monkeypatch.setattr("app.validators.VACATION_MAX_WEEKLY_FIRST_CHOICE_HOURS", 39)
    try:
        validate_schedule(schedule, "vacation")
    except ValueError as exc:
        assert "방학 중 근로는 주 39시간까지" in str(exc)
        assert "주 40시간 선택" in str(exc)
    else:
        raise AssertionError("방학 주간 상한 초과가 거부되지 않았습니다")
    # 학기 모드에는 주 40시간 검증이 없다.
    validate_schedule(schedule, "semester")


def test_admin_edit_in_vacation_mode_forces_closed_slots():
    reset_db()
    seed_student()
    with TestClient(app) as client:
        login_admin(client)
        switch_term_mode(client, "vacation")
        student_id = client.get("/api/admin/students").json()["students"][0]["id"]
        schedule = build_schedule()
        schedule["월"]["9"] = "first"
        schedule["월"]["10"] = "first"
        schedule["토"]["10"] = "first"
        saved = client.put(f"/api/admin/students/{student_id}/schedule", json={"schedule": schedule, "state": "draft"})
        assert saved.status_code == 200, saved.text
        result = saved.json()["schedule"]
        assert result["월"]["9"] == "closed"
        assert result["월"]["10"] == "first"
        assert result["토"]["10"] == "closed"


def test_vacation_generation_uses_only_vacation_slots_and_exports_mode():
    reset_db()
    with TestClient(app) as client:
        login_admin(client)
        switch_term_mode(client, "vacation")
        assert client.post("/api/admin/demo/generate-students").status_code == 200

        full_response = client.post("/api/admin/demo/generate-full", json={"min_staff": 3})
        assert full_response.status_code == 200, full_response.text
        full_run = full_response.json()["run"]
        assert full_run["summary"]["term_mode"] == "vacation"
        assert full_run["full_schedule"]["토"] == {}
        assert sorted(int(hour) for hour in full_run["full_schedule"]["월"]) == list(range(10, 20))
        assert all(item["target_hours"] == item["full_hours"] for item in full_run["student_summary"])

        desk_response = client.post(
            "/api/admin/demo/generate-desk",
            json={"weekly_max_a": 8, "weekly_max_b": 4, "daily_max": 2, "two_person_slots": ["월:9", "월:10", "토:10"]},
        )
        assert desk_response.status_code == 200, desk_response.text
        run = desk_response.json()["run"]
        assert run["desk_schedule"]["토"] == {}
        assert sorted(int(hour) for hour in run["desk_schedule"]["월"]) == list(range(10, 20))
        # 운영하지 않는 칸(월 9시, 토 10시)은 2인 허용 설정에서도 무시된다.
        assert run["summary"]["desk_settings"]["two_person_slots"] == ["월:10"]

        excel = client.get("/api/admin/demo/export.xlsx")
        assert excel.status_code == 200
        from openpyxl import load_workbook
        workbook = load_workbook(io.BytesIO(excel.content))
        full_sheet = workbook["전체시간표"]
        assert [full_sheet.cell(row=row, column=1).value for row in range(5, 17)] == [f"{hour}:00" for hour in range(9, 21)]
        assert full_sheet.cell(row=5, column=2).value == "운영 안 함"   # 월 9시
        assert full_sheet.cell(row=6, column=7).value == "운영 안 함"   # 토 10시
        info = {row[0].value: row[1].value for row in workbook["생성정보"].iter_rows(min_row=2)}
        assert info["근로 모드"] == "방학"


def test_stored_schedule_with_old_21_slot_is_read_without_it():
    reset_db()
    seed_student()
    from app.database import get_student_schedule, save_student_schedule
    with TestClient(app) as client:
        login_admin(client)
        student_id = client.get("/api/admin/students").json()["students"][0]["id"]
    old = build_schedule()
    old["월"]["20"] = "first"
    old["월"]["21"] = "first"
    save_student_schedule(student_id, old, "draft")
    record = get_student_schedule(student_id)
    assert record["schedule"]["월"]["20"] == "first"
    assert "21" not in record["schedule"]["월"]


# ---- 2차 MVP: 근로 모드 화면 ----

def desk_cell(page_text, day, hour):
    import re
    match = re.search(rf'<button type="button" class="desk-count-cell ?([a-z]*)" data-day="{day}" data-hour="{hour}"', page_text)
    assert match, (day, hour)
    return match.group(1)


def test_admin_page_shows_term_mode_segment_chip_and_semester_desk_grid():
    reset_db()
    with TestClient(app) as client:
        login_admin(client)
        page = client.get("/admin").text
        assert 'id="termModeSegment"' in page and 'role="radiogroup"' in page
        assert 'data-mode="semester" class="active" aria-checked="true"' in page
        assert 'id="termModeChip" class="mode-chip semester">학기<' in page
        # 학기: 토 9~14시 운영, 토 15시부터 운영 안 함, 평일 9시·20시 운영
        assert desk_cell(page, "토", 14) == ""
        assert desk_cell(page, "토", 15) == "closed"
        assert desk_cell(page, "월", 9) == ""
        assert desk_cell(page, "월", 20) == ""
        assert '"termModeActiveHours"' not in page  # JS 설정은 객체 키로 들어간다
        assert "termModeActiveHours:" in page


def test_admin_page_desk_grid_follows_vacation_mode():
    reset_db()
    with TestClient(app) as client:
        login_admin(client)
        switch_term_mode(client, "vacation")
        page = client.get("/admin").text
        assert 'data-mode="vacation" class="active" aria-checked="true"' in page
        assert 'class="mode-chip vacation">방학<' in page
        assert desk_cell(page, "월", 9) == "closed"
        assert desk_cell(page, "월", 10) == ""
        assert desk_cell(page, "월", 19) == ""
        assert desk_cell(page, "월", 20) == "closed"
        assert desk_cell(page, "토", 10) == "closed"


def test_student_page_shows_semester_mode_and_21_closing_time():
    reset_db()
    seed_student()
    with TestClient(app) as client:
        client.post("/login/student", data={"name": "테스트학생", "student_no": "20260001"})
        page = client.get("/student").text
        assert 'class="mode-chip semester">학기<' in page
        assert "지금은 학기 근로 기간입니다." in page
        assert "평일 09:00~21:00, 토요일 09:00~15:00" in page
        assert "마감 시간인 21:00" in page
        assert "학기 중 오픈 시간은 09:00, 마감 시간은 21:00입니다." in page
        assert '<div class="guide-group wide">' in page  # 오픈·마감은 맨 아래 가로 전체 폭 박스
        assert "18:00~21:00" in page
        assert "22:00" not in page
        assert '"\\ud1a0": [9, 10, 11, 12, 13, 14]' in page  # tojson은 한글을 \u 이스케이프한다("토")
        # 학기: A/B형 월 범위 안내와 기존 근태 문구를 유지한다.
        assert "A형은 월 56~80시간" in page
        assert "데스크 또는 배가 업무가 별도로 배정됩니다." in page
        assert "‘운영 안 함’ 칸은 선택할 수 없습니다." in page
        assert "회색 칸" not in page


def test_student_page_shows_vacation_rules_and_hides_saturday_rules():
    reset_db()
    seed_student()
    with TestClient(app) as client:
        login_admin(client)
        switch_term_mode(client, "vacation")
        # 기간 설정을 해제하면 상시 허용으로 돌아가 학생이 로그인할 수 있다. 모드는 유지된다.
        assert client.delete("/api/admin/student-access").json()["term_mode"] == "vacation"
        client.post("/logout")
        client.post("/login/student", data={"name": "테스트학생", "student_no": "20260001"})
        page = client.get("/student").text
        assert 'class="mode-chip vacation">방학<' in page
        assert "평일 10:00~20:00에만 운영하며 토요일은 운영하지 않습니다." in page
        assert "주 최대 40시간" in page and "한국장학재단" in page
        # 방학: 오픈·마감 시각만 안내하고, 조기 출근·시간대 배분 기준·토요일 문구는 표시하지 않는다.
        assert "방학 중 오픈 시간은 10:00, 마감 시간은 20:00입니다." in page
        assert '<div class="guide-group wide">' in page  # 오픈·마감은 맨 아래 가로 전체 폭 박스
        assert "조기 출근" not in page
        assert "시간대 배분 기준" not in page and "특수 시간대" not in page
        assert "시험기간에는 토요일" not in page
        assert '"\\ud1a0": []' in page  # "토": []
        assert 'termMode: "vacation"' in page
        # 방학: 근로유형 선택은 유지하되 A/B형 월 범위 문구 대신 주 40시간만 안내한다.
        assert 'id="studentWorkType"' in page
        assert "A형 (방학 중 주 최대 40시간)" in page and "B형 (방학 중 주 최대 40시간)" in page
        assert "A형은 월 56~80시간" not in page and "월 56~80시간" not in page
        assert "근로유형과 관계없이 1순위 근로시간을 주 최대 40시간" in page
        assert "데스크 업무가 별도로 배정됩니다." in page and "배가 업무" not in page
        assert "근태관리 프로그램(엑셀출석부)" in page
        assert "‘운영 안 함’ 칸은 선택할 수 없습니다." in page


def first_choice_schedule(hours):
    """월요일 10시부터 1순위를 hours시간(하루 최대 4시간 연속 규칙 안에서) 칠한 시간표."""
    schedule = build_schedule()
    for day in ["월", "화", "수", "목", "금"]:
        for hour in (10, 11, 12, 13):
            if hours <= 0:
                return schedule
            schedule[day][str(hour)] = "first"
            hours -= 1
    return schedule


def test_ab_weekly_warnings_apply_only_in_semester():
    reset_db()
    seed_student(work_type="A")
    with TestClient(app) as client:
        client.post("/login/student", data={"name": "테스트학생", "student_no": "20260001"})
        # 학기: A형 주 권장 14~20시간보다 적으면 경고가 나온다.
        semester = client.put("/api/me/schedule", json={"schedule": first_choice_schedule(4), "state": "submitted"})
        assert semester.status_code == 200
        assert semester.json()["warnings"]
        client.post("/logout")

        login_admin(client)
        switch_term_mode(client, "vacation")
        client.delete("/api/admin/student-access")
        client.post("/logout")

        # 방학: A/B형 월 범위 경고는 없고, 주 40시간 상한만 적용된다.
        client.post("/login/student", data={"name": "테스트학생", "student_no": "20260001"})
        vacation = client.put("/api/me/schedule", json={"schedule": first_choice_schedule(4), "state": "submitted"})
        assert vacation.status_code == 200
        assert vacation.json()["warnings"] == []


def test_validators_skip_ab_warnings_in_vacation():
    from app.validators import weekly_first_choice_warnings
    schedule = first_choice_schedule(2)
    assert weekly_first_choice_warnings(schedule, "A", "semester")
    assert weekly_first_choice_warnings(schedule, "A", "vacation") == []


def test_pages_and_api_are_not_cached_but_static_files_are():
    reset_db()
    with TestClient(app) as client:
        assert client.get("/").headers["cache-control"] == "no-store"
        assert client.get("/health").headers["cache-control"] == "no-store"
        login_admin(client)
        assert client.get("/admin").headers["cache-control"] == "no-store"
        assert client.get("/api/admin/students").headers["cache-control"] == "no-store"
        assert client.get("/static/style.css").headers.get("cache-control") != "no-store"


# --- 관리자 초기화 (docs/spec.md 5.8) ---------------------------------------


def table_counts():
    from app.database import (
        SessionLocal, Schedule, ScheduleAudit, ScheduleRevision, ScheduleRun, Student, SystemSetting,
    )
    from sqlalchemy import func, select
    with SessionLocal() as session:
        count = lambda model: session.scalar(select(func.count()).select_from(model))
        return {
            "students": count(Student),
            "schedules": count(Schedule),
            "revisions": count(ScheduleRevision),
            "audits": count(ScheduleAudit),
            "runs": count(ScheduleRun),
            "settings": {row.key: row.value for row in session.scalars(select(SystemSetting)).all()},
        }


def seed_reset_data(client):
    """학생 2명이 각각 시간표를 저장(이력 생성)하고, 생성 결과 1건이 있는 상태를 만든다."""
    from app.database import save_schedule_run
    seed_student("초기화학생1", "20269001", "A")
    seed_student("초기화학생2", "20269002", "B")
    for name, no, state in [("초기화학생1", "20269001", "draft"), ("초기화학생2", "20269002", "submitted")]:
        client.post("/login/student", data={"name": name, "student_no": no})
        assert client.put("/api/me/schedule", json={"schedule": first_choice_schedule(4), "state": state}).status_code == 200
        client.post("/logout")
    save_schedule_run({"full_schedule": {}, "desk_schedule": {}, "student_summary": [], "summary": {}})
    login_admin(client)


def test_api_docs_pages_are_disabled():
    reset_db()
    with TestClient(app) as client:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert client.get(path).status_code == 404, path


def test_reset_apis_require_admin():
    reset_db()
    with TestClient(app) as client:
        assert client.get("/api/admin/reset/status").status_code == 401
        assert client.post("/api/admin/reset/backup").status_code == 401
        assert client.post("/api/admin/reset/schedules", json={"confirm_text": "스케줄 초기화"}).status_code == 401
        assert client.post("/api/admin/reset/all", json={"confirm_text": "전체 초기화"}).status_code == 401


def test_reset_schedules_only_keeps_students_history_and_settings():
    reset_db()
    with TestClient(app) as client:
        seed_reset_data(client)
        before = table_counts()
        assert before["students"] == 2 and before["schedules"] == 2 and before["runs"] == 1
        assert before["revisions"] >= 2 and before["audits"] >= 2

        # 학생 입력이 열려 있으면 409
        opened = client.post("/api/admin/reset/schedules", json={"confirm_text": "스케줄 초기화"})
        assert opened.status_code == 409
        assert table_counts()["schedules"] == 2

        switch_term_mode(client, "vacation")  # 모드 저장 시 스케줄만 초기화가 함께 돈다(5.2)
        assert table_counts()["schedules"] == 0
        # 입력을 잠깐 열어 학생이 새 모드로 다시 저장한 뒤, 다시 잠근다
        client.delete("/api/admin/student-access")
        client.post("/logout")
        client.post("/login/student", data={"name": "초기화학생1", "student_no": "20269001"})
        assert client.put("/api/me/schedule", json={"schedule": first_choice_schedule(4), "state": "draft"}).status_code == 200
        client.post("/logout")
        login_admin(client)
        assert client.post("/api/admin/student-access/lock").status_code == 200
        before = table_counts()
        assert before["schedules"] == 1

        # 확인 문구가 다르면 422
        wrong = client.post("/api/admin/reset/schedules", json={"confirm_text": "스케줄초기화"})
        assert wrong.status_code == 422
        assert "스케줄 초기화" in wrong.json()["detail"]
        assert table_counts()["schedules"] == 1

        done = client.post("/api/admin/reset/schedules", json={"confirm_text": " 스케줄 초기화 "})
        assert done.status_code == 200, done.text
        body = done.json()
        assert body["kind"] == "schedules" and body["deleted"]["schedules"] == 1

        after = table_counts()
        assert after["schedules"] == 0 and after["runs"] == 0
        assert after["students"] == 2
        assert after["revisions"] == before["revisions"] and after["audits"] == before["audits"]
        assert after["settings"]["term_mode"] == "vacation"
        assert after["settings"]["student_access_manual_lock"] == "1"
        assert after["settings"]["last_reset_kind"] == "schedules"
        assert after["settings"]["last_reset_by"] == "admin01"
        assert body["status"]["last_reset_kind_label"] == "스케줄만 초기화"


def test_full_reset_requires_recent_backup_and_deletes_everything_but_settings():
    reset_db()
    with TestClient(app) as client:
        seed_reset_data(client)
        assert client.post("/api/admin/student-access/lock").status_code == 200

        # 백업 없이 실행하면 409
        no_backup = client.post("/api/admin/reset/all", json={"confirm_text": "전체 초기화"})
        assert no_backup.status_code == 409
        assert "백업" in no_backup.json()["detail"]
        assert client.get("/api/admin/reset/status").json()["backup_valid"] is False

        # 백업 파일: 학생 명단 + 최신 스케줄 + 최신 생성 결과
        backup = client.post("/api/admin/reset/backup")
        assert backup.status_code == 200
        assert backup.headers["content-disposition"].startswith('attachment; filename="lissurary-backup-')
        data = backup.json()
        assert data["student_count"] == 2 and data["schedule_count"] == 2
        assert {s["student_no"] for s in data["students"]} == {"20269001", "20269002"}
        assert all(s["schedule"]["schedule"]["월"]["10"] == "first" for s in data["students"])
        assert data["latest_schedule_run"] is not None
        status = client.get("/api/admin/reset/status").json()
        assert status["backup_valid"] is True and status["last_backup_by"] == "admin01"

        # 확인 문구가 다르면 422, 아무것도 지우지 않는다
        assert client.post("/api/admin/reset/all", json={"confirm_text": "스케줄 초기화"}).status_code == 422
        assert table_counts()["students"] == 2

        done = client.post("/api/admin/reset/all", json={"confirm_text": "전체 초기화"})
        assert done.status_code == 200, done.text
        deleted = done.json()["deleted"]
        assert deleted["students"] == 2 and deleted["schedules"] == 2 and deleted["schedule_runs"] == 1
        assert deleted["schedule_revisions"] >= 2 and deleted["schedule_audits"] >= 2

        after = table_counts()
        assert (after["students"], after["schedules"], after["revisions"], after["audits"], after["runs"]) == (0, 0, 0, 0, 0)
        # 입력기간·근로 모드 설정은 유지하고, 사용한 백업 기록은 소모된다
        assert after["settings"]["student_access_manual_lock"] == "1"
        assert after["settings"]["last_reset_kind"] == "all"
        assert after["settings"]["last_backup_at"] == ""

        # 같은 백업으로 다시 실행할 수 없다
        assert client.post("/api/admin/reset/all", json={"confirm_text": "전체 초기화"}).status_code == 409
        # 관리자 화면은 그대로 쓸 수 있고 학생 목록은 비어 있다
        assert client.get("/api/admin/students").json()["students"] == []
        client.delete("/api/admin/student-access")  # 입력을 열어도 지워진 학생은 로그인할 수 없다
        client.post("/logout")
        login = client.post("/login/student", data={"name": "초기화학생1", "student_no": "20269001"}, follow_redirects=False)
        assert login.status_code == 401


def test_full_reset_blocked_while_open_and_after_backup_expires():
    from datetime import timedelta
    from app.database import AccessConflictError, reset_students_and_schedules, utcnow
    reset_db()
    with TestClient(app) as client:
        seed_reset_data(client)
        assert client.post("/api/admin/reset/backup").status_code == 200
        # 백업이 있어도 학생 입력이 열려 있으면 409
        assert client.post("/api/admin/reset/all", json={"confirm_text": "전체 초기화"}).status_code == 409
        assert client.post("/api/admin/student-access/lock").status_code == 200

    # 백업 후 10분이 지나면 거부
    try:
        reset_students_and_schedules("전체 초기화", "admin01", now=utcnow() + timedelta(minutes=11))
    except AccessConflictError as exc:
        assert "10분" in str(exc)
    else:
        raise AssertionError("만료된 백업으로 전체 초기화가 실행되었습니다.")
    assert table_counts()["students"] == 2


# ---- 2차 MVP: 입력 상태 3칸(상시 열림/기간 지정/잠금) + 저장 1개 ----

OPEN_WINDOW = {"start_at": "2020-01-01T09:00", "end_at": "2099-01-01T09:00"}
FUTURE_WINDOW = {"start_at": "2099-01-01T09:00", "end_at": "2099-01-02T09:00"}


def test_access_mode_switch_keeps_saved_dates():
    reset_db()
    with TestClient(app) as client:
        login_admin(client)
        initial = client.get("/api/admin/student-access").json()
        assert initial["access_mode"] == "always" and initial["is_open"] is True and initial["configured"] is False

        window = client.put("/api/admin/student-access", json={"access_mode": "window", **FUTURE_WINDOW})
        assert window.status_code == 200
        assert window.json()["access_mode"] == "window" and window.json()["is_open"] is False

        # 잠금·상시 열림으로 바꿀 때 날짜를 보내지 않아도 되고, 보관된 날짜는 지워지지 않는다.
        locked = client.put("/api/admin/student-access", json={"access_mode": "locked"})
        assert locked.status_code == 200
        assert locked.json()["access_mode"] == "locked" and locked.json()["manual_lock"] is True
        assert locked.json()["start_at"] == FUTURE_WINDOW["start_at"]
        always = client.put("/api/admin/student-access", json={"access_mode": "always"})
        assert always.json()["is_open"] is True and always.json()["configured"] is False
        assert always.json()["end_at"] == FUTURE_WINDOW["end_at"]

        # 기간 지정은 날짜가 둘 다 있어야 한다.
        missing = client.put("/api/admin/student-access", json={"access_mode": "window", "start_at": "2099-01-01T09:00"})
        assert missing.status_code == 422
        bad_order = client.put("/api/admin/student-access", json={"access_mode": "window", "start_at": "2099-01-02T09:00", "end_at": "2099-01-01T09:00"})
        assert bad_order.status_code == 422

        # 예전 버튼용 API(즉시 잠금 / 기간 해제)도 날짜를 지우지 않는다.
        assert client.post("/api/admin/student-access/lock").json()["access_mode"] == "locked"
        cleared = client.delete("/api/admin/student-access").json()
        assert cleared["access_mode"] == "always" and cleared["start_at"] == FUTURE_WINDOW["start_at"]


def test_mode_change_blocked_only_when_open_before_and_after_save():
    reset_db()
    with TestClient(app) as client:
        login_admin(client)
        # 상시 열림 → 상시 열림: 막힘
        blocked = client.put("/api/admin/student-access", json={"access_mode": "always", "term_mode": "vacation", "confirm_mode_change": True})
        assert blocked.status_code == 409
        # 상시 열림 → 지금이 포함된 기간: 막힘
        blocked_window = client.put("/api/admin/student-access", json={"access_mode": "window", **OPEN_WINDOW, "term_mode": "vacation", "confirm_mode_change": True})
        assert blocked_window.status_code == 409
        assert client.get("/api/admin/student-access").json()["access_mode"] == "always"

        # 상시 열림 → 잠금 + 방학: 한 번 저장으로 잠그고 모드를 바꾼다.
        locked = client.put("/api/admin/student-access", json={"access_mode": "locked", "term_mode": "vacation", "confirm_mode_change": True})
        assert locked.status_code == 200, locked.text
        body = locked.json()
        assert body["mode_changed"] is True and body["term_mode"] == "vacation"
        assert body["access_mode"] == "locked" and body["is_open"] is False

        # 잠금 → 상시 열림 + 학기: 저장 전이 닫혀 있으므로 허용(모드를 바꾼 뒤 연다).
        reopened = client.put("/api/admin/student-access", json={"access_mode": "always", "term_mode": "semester", "confirm_mode_change": True})
        assert reopened.status_code == 200, reopened.text
        assert reopened.json()["term_mode"] == "semester" and reopened.json()["is_open"] is True

        # 열린 기간 → 아직 시작 전인 기간 + 방학: 저장 후 닫히므로 허용.
        assert client.put("/api/admin/student-access", json={"access_mode": "window", **OPEN_WINDOW}).json()["is_open"] is True
        future = client.put("/api/admin/student-access", json={"access_mode": "window", **FUTURE_WINDOW, "term_mode": "vacation", "confirm_mode_change": True})
        assert future.status_code == 200, future.text
        assert future.json()["term_mode"] == "vacation" and future.json()["is_open"] is False


def test_access_mode_is_derived_for_databases_saved_before_the_mode_key():
    reset_db()
    from app.database import ACCESS_MANUAL_LOCK_KEY, ACCESS_END_KEY, ACCESS_START_KEY, SessionLocal, _set_setting, student_access_status
    with SessionLocal() as session:
        _set_setting(session, ACCESS_START_KEY, "2099-01-01T00:00:00+00:00")
        _set_setting(session, ACCESS_END_KEY, "2099-01-02T00:00:00+00:00")
        _set_setting(session, ACCESS_MANUAL_LOCK_KEY, "1")
        session.commit()
    assert student_access_status()["access_mode"] == "locked"
    with SessionLocal() as session:
        _set_setting(session, ACCESS_MANUAL_LOCK_KEY, "0")
        session.commit()
    status = student_access_status()
    assert status["access_mode"] == "window" and status["reason"] == "not_started"


def test_admin_page_has_access_mode_segment_single_save_and_danger_zone():
    reset_db()
    with TestClient(app) as client:
        login_admin(client)
        page = client.get("/admin").text
        assert 'id="accessModeSegment"' in page
        for key, label in [("always", "상시 열림"), ("window", "기간 지정"), ("locked", "잠금")]:
            assert f'data-access-mode="{key}"' in page and label in page
        assert 'id="saveAccessButton"' in page
        assert "lockStudentAccessButton" not in page and "clearAccessWindowButton" not in page
        assert 'id="dangerZone"' in page
        for element_id in ["resetBackupButton", "resetSchedulesConfirm", "resetSchedulesButton", "resetAllConfirm", "resetAllButton"]:
            assert f'id="{element_id}"' in page
        assert "accessModeLabels:" in page


def test_screens_have_no_developer_or_demo_wording():
    reset_db()
    with TestClient(app) as client:
        login_page = client.get("/").text
        assert "개발 담당자" not in login_page
        assert "관리자 전용" in login_page
        login_admin(client)
        page = client.get("/admin").text
        assert "최초 배포" not in page
        assert "users_template_v46" not in page
        assert 'href="/static/students_template.csv"' in page
        assert client.get("/static/students_template.csv").status_code == 200
        no_run = client.get("/api/admin/demo/export.xlsx")
        assert no_run.status_code == 404
        assert "데모" not in no_run.json()["detail"]


def test_dummy_tool_is_hidden_and_blocked_when_test_tools_are_off(monkeypatch):
    import app.main as main_module

    reset_db()
    with TestClient(app) as client:
        login_admin(client)
        assert 'id="generateDummyButton"' in client.get("/admin").text

        monkeypatch.setattr(main_module, "ENABLE_TEST_TOOLS", False)
        page = client.get("/admin").text
        assert 'id="generateDummyButton"' not in page and "더미데이터" not in page
        blocked = client.post("/api/admin/demo/generate-students")
        assert blocked.status_code == 404
        assert client.get("/api/admin/students").json()["students"] == []


def test_csv_example_opens_in_excel_and_uploads_as_is_or_saved_by_excel():
    reset_db()
    with TestClient(app) as client:
        login_admin(client)
        example = client.get("/static/students_template.csv").content
        # BOM이 있어야 Windows 엑셀이 UTF-8로 열어 한글이 깨지지 않는다.
        assert example.startswith(b"\xef\xbb\xbf")
        response = client.post(
            "/api/admin/import-users",
            data={"mode": "merge"},
            files={"file": ("students.csv", example, "text/csv")},
        )
        assert response.status_code == 200
        names = {row["name"] for row in client.get("/api/admin/students").json()["students"]}
        assert names == {"김학생", "이학생", "박학생"}

        # 엑셀에서 "CSV (쉼표로 분리)"로 다시 저장하면 CP949가 된다.
        saved_by_excel = example.decode("utf-8-sig").replace("김학생", "김학생수정").encode("cp949")
        response = client.post(
            "/api/admin/import-users",
            data={"mode": "merge"},
            files={"file": ("students.csv", saved_by_excel, "text/csv")},
        )
        assert response.status_code == 200
        names = {row["name"] for row in client.get("/api/admin/students").json()["students"]}
        assert "김학생수정" in names


def test_legacy_one_shot_generate_endpoint_is_removed():
    reset_db()
    with TestClient(app) as client:
        login_admin(client)
        # 예전 v4.2 "한 번에 생성" 주소. 화면은 전체(generate-full) → 데스크(generate-desk) 두 단계만 쓴다.
        assert client.post("/api/admin/demo/generate-schedules").status_code in (404, 405)


def test_schedule_generation_is_blocked_while_student_input_is_open():
    reset_db()
    with TestClient(app) as client:
        login_admin(client)
        assert client.post("/api/admin/demo/generate-students").status_code == 200
        # 새 DB는 상시 열림이다.
        assert client.get("/api/admin/student-access").json()["is_open"] is True
        desk_payload = {"weekly_max_a": 8, "weekly_max_b": 4, "daily_max": 2, "two_person_slots": []}
        for url, payload in [
            ("/api/admin/demo/generate-full", {"min_staff": 5}),
            ("/api/admin/demo/generate-desk", desk_payload),
        ]:
            blocked = client.post(url, json=payload)
            assert blocked.status_code == 409, url
            assert "잠금" in blocked.json()["detail"]
        assert client.get("/api/admin/demo/latest").json()["run"] is None

        assert client.put("/api/admin/student-access", json={"access_mode": "locked"}).status_code == 200
        assert client.post("/api/admin/demo/generate-full", json={"min_staff": 5}).status_code == 200
        assert client.post("/api/admin/demo/generate-desk", json=desk_payload).status_code == 200

        # 지금이 포함된 기간이면 열림이라 다시 막힌다.
        reopened = client.put("/api/admin/student-access", json={"access_mode": "always"})
        assert reopened.status_code == 200 and reopened.json()["is_open"] is True
        assert client.post("/api/admin/demo/generate-full", json={"min_staff": 5}).status_code == 409


def test_schedules_tab_has_generation_lock_notice():
    reset_db()
    with TestClient(app) as client:
        login_admin(client)
        page = client.get("/admin").text
        assert 'id="generateLockNotice"' in page


def test_admin_page_has_schedule_hour_totals_and_desk_drag_hint():
    reset_db()
    with TestClient(app) as client:
        login_admin(client)
        page = client.get("/admin").text
        assert 'id="studentSchedulePopupTotals"' in page
        assert "누른 채 밀면 지나간 칸이 한 번에" in page
