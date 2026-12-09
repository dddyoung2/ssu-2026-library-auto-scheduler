from __future__ import annotations

import csv
import io
import json
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Literal

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from starlette.middleware.sessions import SessionMiddleware

from app.config import (
    APP_TITLE,
    COOKIE_SECURE,
    DAYS,
    ENABLE_TEST_TOOLS,
    HOURS,
    MAX_CONSECUTIVE_AVAILABLE,
    SESSION_SECRET,
    STATIC_DIR,
    STATUS_META,
    TEMPLATES_DIR,
    ACCESS_MODE_LABELS,
    TERM_MODE_ACTIVE_HOURS,
    TERM_MODE_LABELS,
    VACATION_MAX_WEEKLY_FIRST_CHOICE_HOURS,
    WORK_TYPE_LIMITS,
    active_hours,
)
from app.admin_auth import admin_id_is_active, load_admin_credentials
from app.database import (
    SEOUL_TZ,
    AccessConflictError,
    active_student_count,
    admin_students,
    authenticate_student,
    build_reset_backup,
    create_student,
    generate_dummy_students,
    get_student,
    get_student_schedule,
    get_term_mode,
    init_database,
    latest_schedule_run,
    ping_database,
    reset_schedules_only,
    reset_status,
    reset_students_and_schedules,
    save_schedule_run,
    save_student_schedule,
    schedule_count,
    schedule_generation_readiness,
    student_access_status,
    set_student_access,
    lock_student_access,
    clear_student_access_window,
    scheduler_students,
    sync_students,
    update_student,
    update_work_type,
)
from app.demo_scheduler import build_demo_schedules, build_desk_from_full, build_full_demo
from app.exports import build_demo_workbook
from app.validators import default_schedule, validate_schedule, weekly_first_choice_warnings

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_database()
    yield


# 자동 API 문서(/docs, /redoc, /openapi.json)는 끈다. 관리자 API 목록이 외부에 노출되지 않도록 한다.
app = FastAPI(title=APP_TITLE, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET,
    same_site="lax",
    https_only=COOKIE_SECURE,
    max_age=60 * 60 * 8,
)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.middleware("http")
async def no_store_pages(request: Request, call_next):
    """로그인이 필요한 화면·API는 브라우저가 저장하지 않게 한다.

    로그아웃 후 뒤로가기를 눌러도 이전 관리자·학생 화면이 캐시에서 다시 보이지 않도록 한다.
    """
    response = await call_next(request)
    if not request.url.path.startswith("/static"):
        response.headers["Cache-Control"] = "no-store"
    return response


templates = Jinja2Templates(directory=TEMPLATES_DIR)


class SchedulePayload(BaseModel):
    schedule: dict
    state: Literal["draft", "submitted"]


class WorkTypePayload(BaseModel):
    work_type: str


class StudentCreatePayload(BaseModel):
    name: str
    student_no: str
    work_type: str = ""
    active: bool = True


class StudentUpdatePayload(BaseModel):
    name: str
    student_no: str
    work_type: str = ""
    active: bool = True


class FullScheduleSettings(BaseModel):
    min_staff: int = 5


class DeskScheduleSettings(BaseModel):
    weekly_max_a: int
    weekly_max_b: int
    daily_max: int
    two_person_slots: list[str] = []


class StudentAccessWindowPayload(BaseModel):
    # 생략하면 기간 지정(예전 화면 호환). 기간 지정일 때만 start_at/end_at이 필수다.
    access_mode: Literal["always", "window", "locked"] | None = None
    start_at: str = ""
    end_at: str = ""
    # 생략하면 현재 근로 모드 유지. 바꾸려면 confirm_mode_change=true가 필요하다(스케줄만 초기화가 함께 실행됨).
    term_mode: Literal["semester", "vacation"] | None = None
    confirm_mode_change: bool = False


class AdminSchedulePayload(BaseModel):
    schedule: dict
    state: Literal["draft", "submitted"]


class ResetPayload(BaseModel):
    # 실수 방지용으로 관리자가 직접 입력하는 문구("스케줄 초기화" / "전체 초기화").
    confirm_text: str = ""


def current_student_id(request: Request) -> int:
    student_id = request.session.get("student_id")
    if not isinstance(student_id, int):
        raise HTTPException(status_code=401, detail="학생 로그인이 필요합니다.")
    if not student_access_status()["is_open"]:
        request.session.clear()
        raise HTTPException(status_code=423, detail="학생 시간표 입력 기간이 종료되어 현재 수정할 수 없습니다.")
    return student_id


def require_input_locked_for_generation() -> None:
    """시간표 생성은 학생 입력이 닫혀 있을 때만 허용한다.

    학생이 시간표를 다시 저장하면 생성 결과가 지워지므로(save_student_schedule), 입력이 열린 채로
    생성하면 결과나 이미 받은 엑셀이 최신 제출과 어긋날 수 있다. 관리자 대리수정·초기화와 같은 기준.
    """
    if student_access_status()["is_open"]:
        raise HTTPException(status_code=409, detail="학생 입력이 열려 있어 시간표를 작성할 수 없습니다. 입력 상태를 잠금으로 저장한 뒤 작성해 주세요.")


def require_admin(request: Request) -> None:
    admin_id = request.session.get("admin_id")
    if request.session.get("admin") is not True or not isinstance(admin_id, str) or not admin_id_is_active(admin_id):
        request.session.clear()
        raise HTTPException(status_code=401, detail="관리자 로그인이 필요합니다.")


def authenticate_admin(user_id: str, password: str) -> str | None:
    # data/admins.csv를 로그인할 때마다 다시 읽으므로 파일 수정이 즉시 다음 로그인에 반영됩니다.
    for configured_id, configured_password in load_admin_credentials():
        if secrets.compare_digest(user_id, configured_id) and secrets.compare_digest(password, configured_password):
            return configured_id
    return None


@app.api_route("/health", methods=["GET", "HEAD"])
def health(db: bool = False):
    # /health: Render 헬스체크용. DB를 건드리지 않아 DB 장애로 웹 서버가 재시작되지 않습니다.
    # /health?db=1: 외부 핑용. DB에 SELECT 1까지 보내 Render 웹 서비스와 Supabase를 함께 깨어 있게 합니다.
    # HEAD도 받는 이유: 일부 업타임 모니터는 기본으로 HEAD 요청을 보냅니다.
    if not db:
        return {"status": "ok"}
    try:
        ping_database()
    except Exception:
        logger.exception("Health check DB ping failed")
        # 오류 상세(접속 주소 등)는 응답에 싣지 않고 로그에만 남깁니다.
        return JSONResponse({"status": "error", "db": "error"}, status_code=503)
    return {"status": "ok", "db": "ok"}


@app.get("/", response_class=HTMLResponse)
def landing(request: Request):
    if request.session.get("student_id"):
        return RedirectResponse("/student", status_code=303)
    if request.session.get("admin"):
        return RedirectResponse("/admin", status_code=303)
    return templates.TemplateResponse(request, "login.html", {"title": APP_TITLE, "student_access": student_access_status()})


@app.post("/login/student")
def student_login(request: Request, name: str = Form(...), student_no: str = Form(...)):
    access = student_access_status()
    if not access["is_open"]:
        return templates.TemplateResponse(
            request,
            "login.html",
            {"title": APP_TITLE, "student_error": access["message"], "student_access": access},
            status_code=423,
        )
    student = authenticate_student(name, student_no)
    if student is None:
        if active_student_count() == 0:
            message = "아직 등록된 근로학생 명단이 없습니다. 담당자가 명단을 등록한 뒤 로그인해 주세요."
        else:
            message = "등록된 근로학생 정보와 일치하지 않습니다. 이름과 학번을 확인해 주세요."
        return templates.TemplateResponse(
            request,
            "login.html",
            {"title": APP_TITLE, "student_error": message, "student_access": access},
            status_code=401,
        )
    request.session.clear()
    request.session["student_id"] = student.id
    return RedirectResponse("/student", status_code=303)


@app.post("/login/admin")
def admin_login(request: Request, user_id: str = Form(...), password: str = Form(...)):
    matched_admin = authenticate_admin(user_id.strip(), password)
    if matched_admin is None:
        return templates.TemplateResponse(
            request,
            "login.html",
            {"title": APP_TITLE, "admin_error": "관리자 아이디 또는 비밀번호가 올바르지 않습니다."},
            status_code=401,
        )
    request.session.clear()
    request.session["admin"] = True
    request.session["admin_id"] = matched_admin
    return RedirectResponse("/admin", status_code=303)


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/", status_code=303)


@app.get("/student", response_class=HTMLResponse)
def student_page(request: Request):
    if not student_access_status()["is_open"]:
        request.session.clear()
        return RedirectResponse("/", status_code=303)
    student_id = current_student_id(request)
    student = get_student(student_id)
    if student is None or not student.active:
        request.session.clear()
        return RedirectResponse("/", status_code=303)
    mode = get_term_mode()
    return templates.TemplateResponse(
        request,
        "student.html",
        {
            "title": APP_TITLE,
            "student": student,
            "days": DAYS,
            "hours": HOURS,
            # 근로 모드별 운영 칸: 화면은 이 목록에 없는 칸을 '운영 안 함'으로 닫는다.
            "term_mode": mode,
            "term_mode_label": TERM_MODE_LABELS[mode],
            "active_hours": {day: active_hours(day, mode) for day in DAYS},
            "vacation_max_weekly": VACATION_MAX_WEEKLY_FIRST_CHOICE_HOURS,
            "status_meta": STATUS_META,
            "max_consecutive": MAX_CONSECUTIVE_AVAILABLE,
            "work_type_limits": WORK_TYPE_LIMITS,
        },
    )


@app.get("/api/me/schedule")
def api_get_schedule(request: Request):
    student_id = current_student_id(request)
    student = get_student(student_id)
    if student is None or not student.active:
        request.session.clear()
        raise HTTPException(status_code=401, detail="현재 활성화된 근로학생 계정이 아닙니다.")
    mode = get_term_mode()
    record = get_student_schedule(student_id)
    if record is None:
        record = {"schedule": default_schedule(mode), "state": "not_started", "saved_at": None, "submitted_at": None}
    return {**record, "work_type": student.work_type, "term_mode": mode}


@app.put("/api/me/work-type")
def api_me_work_type(request: Request, payload: WorkTypePayload):
    student_id = current_student_id(request)
    student = get_student(student_id)
    if student is None or not student.active:
        request.session.clear()
        raise HTTPException(status_code=401, detail="현재 활성화된 근로학생 계정이 아닙니다.")
    try:
        update_work_type(student_id, payload.work_type)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "work_type": payload.work_type.strip().upper()}


@app.put("/api/me/schedule")
def api_save_schedule(request: Request, payload: SchedulePayload):
    student_id = current_student_id(request)
    student = get_student(student_id)
    if student is None or not student.active:
        request.session.clear()
        raise HTTPException(status_code=401, detail="현재 활성화된 근로학생 계정이 아닙니다.")
    if payload.state == "submitted" and student.work_type not in {"A", "B"}:
        raise HTTPException(status_code=422, detail="최종 제출 전에 근로유형 A 또는 B를 선택해 주세요.")
    mode = get_term_mode()
    try:
        schedule = validate_schedule(payload.schedule, mode)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    warnings = weekly_first_choice_warnings(schedule, student.work_type, mode) if payload.state == "submitted" else []
    meta = save_student_schedule(student_id, schedule, payload.state)
    return {"ok": True, **meta, "schedule": schedule, "work_type": student.work_type, "warnings": warnings}


@app.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request):
    require_admin(request)
    return templates.TemplateResponse(
        request,
        "admin.html",
        {
            "title": APP_TITLE,
            "days": DAYS,
            "hours": HOURS,
            "term_mode": get_term_mode(),
            "term_mode_labels": TERM_MODE_LABELS,
            # 데스크 2인 설정 그리드가 모드 변경 직후에도 운영 칸을 다시 그릴 수 있도록 두 모드 모두 넘긴다.
            "term_mode_active_hours": TERM_MODE_ACTIVE_HOURS,
            "access_mode_labels": ACCESS_MODE_LABELS,
            "test_tools_enabled": ENABLE_TEST_TOOLS,
            "admin_id": request.session.get("admin_id", "관리자"),
            "status_meta": STATUS_META,
        },
    )


@app.get("/api/admin/students")
def api_admin_students(request: Request):
    require_admin(request)
    return {"students": admin_students(), "readiness": schedule_generation_readiness()}




@app.get("/api/admin/student-access")
def api_admin_student_access(request: Request):
    require_admin(request)
    # schedule_count: 근로 모드를 바꾸면 초기화될 스케줄 수(확인창 문구용)
    return {**student_access_status(), "schedule_count": schedule_count()}


@app.put("/api/admin/student-access")
def api_admin_set_student_access(request: Request, payload: StudentAccessWindowPayload):
    require_admin(request)
    try:
        return set_student_access(
            payload.access_mode,
            payload.start_at,
            payload.end_at,
            payload.term_mode,
            confirm_mode_change=payload.confirm_mode_change,
        )
    except AccessConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/admin/student-access/lock")
def api_admin_lock_student_access(request: Request):
    require_admin(request)
    return lock_student_access()


@app.delete("/api/admin/student-access")
def api_admin_clear_student_access(request: Request):
    require_admin(request)
    return clear_student_access_window()


# --- 관리자 초기화 (docs/spec.md 5.8) ---------------------------------------


@app.get("/api/admin/reset/status")
def api_admin_reset_status(request: Request):
    require_admin(request)
    return reset_status()


@app.post("/api/admin/reset/backup")
def api_admin_reset_backup(request: Request):
    """학생 명단 + 최신 스케줄 + 최신 생성 결과를 JSON 파일로 내려준다. 받은 시각부터 10분간 전체 초기화가 허용된다."""
    require_admin(request)
    admin_id = str(request.session.get("admin_id", "관리자"))
    backup = build_reset_backup(admin_id)
    stamp = datetime.fromisoformat(backup["created_at"]).astimezone(SEOUL_TZ).strftime("%Y%m%d-%H%M%S")
    filename = f"lissurary-backup-{stamp}.json"
    return Response(
        content=json.dumps(backup, ensure_ascii=False, indent=2).encode("utf-8"),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/api/admin/reset/schedules")
def api_admin_reset_schedules(request: Request, payload: ResetPayload):
    require_admin(request)
    admin_id = str(request.session.get("admin_id", "관리자"))
    try:
        result = reset_schedules_only(payload.confirm_text, admin_id)
    except AccessConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    logger.warning("관리자 초기화: 스케줄만 초기화 by=%s deleted=%s", admin_id, result["deleted"])
    return {"ok": True, **result, "status": reset_status()}


@app.post("/api/admin/reset/all")
def api_admin_reset_all(request: Request, payload: ResetPayload):
    require_admin(request)
    admin_id = str(request.session.get("admin_id", "관리자"))
    try:
        result = reset_students_and_schedules(payload.confirm_text, admin_id)
    except AccessConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    logger.warning("관리자 초기화: 학생+스케줄 초기화 by=%s deleted=%s", admin_id, result["deleted"])
    return {"ok": True, **result, "status": reset_status()}


@app.get("/api/admin/students/{student_id}/schedule")
def api_admin_get_student_schedule(request: Request, student_id: int):
    require_admin(request)
    student = get_student(student_id)
    if student is None:
        raise HTTPException(status_code=404, detail="학생을 찾을 수 없습니다.")
    record = get_student_schedule(student_id)
    if record is None:
        record = {"schedule": default_schedule(get_term_mode()), "state": "not_started", "saved_at": None, "submitted_at": None}
    return {
        **record,
        "student": {
            "id": student.id,
            "name": student.name,
            "student_no": student.student_no,
            "work_type": student.work_type,
            "active": student.active,
        },
        "student_access": student_access_status(),
    }


@app.put("/api/admin/students/{student_id}/schedule")
def api_admin_update_student_schedule(request: Request, student_id: int, payload: AdminSchedulePayload):
    require_admin(request)
    access = student_access_status()
    if access["is_open"]:
        raise HTTPException(status_code=409, detail="학생 입력기간 중에는 관리자 수정이 잠겨 있습니다. 입력기간 종료 후 수정해 주세요.")
    student = get_student(student_id)
    if student is None:
        raise HTTPException(status_code=404, detail="학생을 찾을 수 없습니다.")
    try:
        schedule = validate_schedule(payload.schedule, get_term_mode())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    state = payload.state if payload.state in {"draft", "submitted"} else "draft"
    admin_id = str(request.session.get("admin_id", "관리자"))
    meta = save_student_schedule(
        student_id,
        schedule,
        state,
        actor_type="admin",
        actor_id=admin_id,
    )
    return {"ok": True, **meta, "schedule": schedule, "edited_by": admin_id}


@app.post("/api/admin/students")
def api_create_student(request: Request, payload: StudentCreatePayload):
    require_admin(request)
    try:
        student_id = create_student(payload.name, payload.student_no, payload.work_type, payload.active)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "student_id": student_id}


@app.put("/api/admin/students/{student_id}")
def api_update_student(request: Request, student_id: int, payload: StudentUpdatePayload):
    require_admin(request)
    try:
        update_student(student_id, payload.name, payload.student_no, payload.work_type, payload.active)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True}


@app.put("/api/admin/students/{student_id}/work-type")
def api_update_work_type(request: Request, student_id: int, payload: WorkTypePayload):
    require_admin(request)
    try:
        update_work_type(student_id, payload.work_type)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True}


@app.post("/api/admin/import-users")
async def api_import_users(
    request: Request,
    file: UploadFile = File(...),
    mode: str = Form("merge"),
):
    require_admin(request)
    if mode not in {"merge", "sync"}:
        raise HTTPException(status_code=400, detail="명단 반영 방식이 올바르지 않습니다.")
    if not file.filename or not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="CSV 파일만 업로드할 수 있습니다.")
    content = await file.read()
    if len(content) > 2_000_000:
        raise HTTPException(status_code=400, detail="파일이 너무 큽니다.")
    try:
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                text = content.decode("cp949")
            except UnicodeDecodeError as exc:
                raise ValueError(
                    "CSV 파일 인코딩을 확인해 주세요. UTF-8 또는 Excel 한글 CSV 형식을 지원합니다."
                ) from exc
        reader = csv.DictReader(io.StringIO(text))
        required = {"name", "student_no", "work_type", "active"}
        if not reader.fieldnames or not required.issubset({field.strip() for field in reader.fieldnames if field}):
            raise ValueError("CSV 열은 name, student_no, work_type, active가 필요합니다.")
        rows = list(reader)
        if mode == "sync" and not any(str(row.get("student_no", "")).strip() for row in rows):
            raise ValueError("전체 명단 동기화에는 학생이 1명 이상 포함되어야 합니다.")
        count = sync_students(rows, deactivate_missing=(mode == "sync"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "count": count, "mode": mode}


@app.post("/api/admin/demo/generate-students")
def api_generate_dummy_students(request: Request):
    require_admin(request)
    if not ENABLE_TEST_TOOLS:
        raise HTTPException(status_code=404, detail="테스트용 도구가 꺼져 있습니다.")
    try:
        count = generate_dummy_students(40)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "count": count}


@app.post("/api/admin/demo/generate-full")
def api_generate_full_schedule(request: Request, payload: FullScheduleSettings):
    require_admin(request)
    require_input_locked_for_generation()
    readiness = schedule_generation_readiness()
    if readiness["active_count"] == 0:
        raise HTTPException(status_code=422, detail="먼저 근로학생 명단을 등록해 주세요.")
    if not readiness["ready"]:
        parts = []
        if readiness["not_submitted"]:
            names = ", ".join(readiness["not_submitted"][:6])
            more = len(readiness["not_submitted"]) - 6
            parts.append(f"최종 미제출 {len(readiness['not_submitted'])}명({names}{f' 외 {more}명' if more > 0 else ''})")
        if readiness["untyped"]:
            parts.append(f"근로유형 미지정 {len(readiness['untyped'])}명")
        raise HTTPException(status_code=422, detail="전원 최종 제출 후 생성할 수 있습니다. " + " / ".join(parts))
    students = scheduler_students()
    if len(students) < payload.min_staff:
        raise HTTPException(status_code=422, detail="설정한 최소 인원보다 학생 수가 적습니다.")
    try:
        result = build_full_demo(students, min_staff=payload.min_staff, mode=get_term_mode())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "run": save_schedule_run(result)}


@app.post("/api/admin/demo/generate-desk")
def api_generate_desk_schedule(request: Request, payload: DeskScheduleSettings):
    require_admin(request)
    require_input_locked_for_generation()
    students = scheduler_students()
    latest = latest_schedule_run()
    if latest is None or not latest.get("full_schedule"):
        raise HTTPException(status_code=422, detail="먼저 전체 시간표를 생성해 주세요.")
    try:
        result = build_desk_from_full(
            students,
            latest,
            weekly_max_a=payload.weekly_max_a,
            weekly_max_b=payload.weekly_max_b,
            daily_max=payload.daily_max,
            two_person_slots=payload.two_person_slots,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "run": save_schedule_run(result)}


@app.post("/api/admin/demo/generate-schedules")
def api_generate_demo_schedules(request: Request):
    """v4.2 호환용 기존 데모 엔드포인트."""
    require_admin(request)
    require_input_locked_for_generation()
    students = scheduler_students()
    if len(students) < 5:
        raise HTTPException(status_code=422, detail="먼저 더미데이터를 생성해 주세요.")
    try:
        result = build_demo_schedules(students, mode=get_term_mode())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "run": save_schedule_run(result)}


@app.get("/api/admin/demo/latest")
def api_latest_demo(request: Request):
    require_admin(request)
    return {"run": latest_schedule_run()}


@app.get("/api/admin/demo/export.xlsx")
def api_export_demo_excel(request: Request):
    require_admin(request)
    run = latest_schedule_run()
    if run is None:
        raise HTTPException(status_code=404, detail="먼저 전체 시간표를 작성해 주세요.")
    data = build_demo_workbook(run)
    return StreamingResponse(
        iter([data]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="lissurary-schedule-{datetime.now(SEOUL_TZ):%Y%m%d}.xlsx"'},
    )



@app.exception_handler(HTTPException)
def http_exception_handler(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    return templates.TemplateResponse(request, "error.html", {"title": APP_TITLE, "message": exc.detail}, status_code=exc.status_code)
