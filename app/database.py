from __future__ import annotations

import csv
import json
import random
from datetime import datetime, timedelta, timezone
from typing import Iterable
from zoneinfo import ZoneInfo

from sqlalchemy import Boolean, DateTime, ForeignKey, String, Text, create_engine, delete, func, select, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import (
    ACCESS_MODE_ALWAYS,
    ACCESS_MODE_LABELS,
    ACCESS_MODE_LOCKED,
    ACCESS_MODE_WINDOW,
    DATABASE_URL,
    DAYS,
    DEFAULT_TERM_MODE,
    HOURS,
    RESET_BACKUP_VALID_MINUTES,
    RESET_CONFIRM_TEXTS,
    RESET_KIND_ALL,
    RESET_KIND_LABELS,
    RESET_KIND_SCHEDULES,
    TERM_MODE_LABELS,
    USERS_CSV,
    active_hours,
    normalize_term_mode,
)
from app.validators import default_schedule, normalize_schedule


class Base(DeclarativeBase):
    pass


class Student(Base):
    __tablename__ = "students"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80), index=True)
    student_no: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    work_type: Mapped[str] = mapped_column(String(5), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    schedule: Mapped["Schedule | None"] = relationship(back_populates="student", uselist=False)


class Schedule(Base):
    __tablename__ = "schedules"

    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), unique=True, index=True)
    schedule_json: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    student: Mapped[Student] = relationship(back_populates="schedule")


class ScheduleRevision(Base):
    __tablename__ = "schedule_revisions"

    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)
    schedule_json: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(20), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class SystemSetting(Base):
    __tablename__ = "system_settings"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class ScheduleAudit(Base):
    __tablename__ = "schedule_audits"

    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)
    actor_type: Mapped[str] = mapped_column(String(20), index=True)
    actor_id: Mapped[str] = mapped_column(String(80), default="")
    state: Mapped[str] = mapped_column(String(20), index=True)
    schedule_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class ScheduleRun(Base):
    __tablename__ = "schedule_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    full_schedule_json: Mapped[str] = mapped_column(Text)
    desk_schedule_json: Mapped[str] = mapped_column(Text)
    student_summary_json: Mapped[str] = mapped_column(Text)
    summary_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine_kwargs = {"pool_pre_ping": True, "connect_args": connect_args}
if DATABASE_URL == "sqlite:///:memory:":
    engine_kwargs["poolclass"] = StaticPool
engine = create_engine(DATABASE_URL, **engine_kwargs)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


SEOUL_TZ = ZoneInfo("Asia/Seoul")
ACCESS_START_KEY = "student_access_start_utc"
ACCESS_END_KEY = "student_access_end_utc"
ACCESS_MANUAL_LOCK_KEY = "student_access_manual_lock"
# 없으면(이전 버전 DB) manual_lock·기간 설정으로 상태를 추정한다. manual_lock 값도 계속 같이 맞춰 둔다.
ACCESS_MODE_KEY = "student_access_mode"
TERM_MODE_KEY = "term_mode"
TERM_MODE_CHANGED_AT_KEY = "term_mode_changed_at"
# 관리자 초기화 기록(docs/spec.md 5.8). 마지막 백업 기록은 전체 초기화 1회에 소모된다.
LAST_BACKUP_AT_KEY = "last_backup_at"
LAST_BACKUP_BY_KEY = "last_backup_by"
LAST_RESET_AT_KEY = "last_reset_at"
LAST_RESET_KIND_KEY = "last_reset_kind"
LAST_RESET_BY_KEY = "last_reset_by"


class AccessConflictError(Exception):
    """현재 학생 입력 상태 때문에 실행할 수 없는 관리자 요청(HTTP 409로 응답)."""


def _setting_value(session, key: str) -> str:
    row = session.get(SystemSetting, key)
    return row.value if row else ""


def _set_setting(session, key: str, value: str) -> None:
    row = session.get(SystemSetting, key)
    if row is None:
        session.add(SystemSetting(key=key, value=value))
    else:
        row.value = value


def _term_mode(session) -> str:
    # 저장된 적 없으면 학기로 간주한다(docs/spec.md 5.2).
    return normalize_term_mode(_setting_value(session, TERM_MODE_KEY))


def get_term_mode() -> str:
    with SessionLocal() as session:
        return _term_mode(session)


def _clear_schedules(session) -> int:
    """스케줄만 초기화: 학생별 최신 시간표와 생성 결과만 지운다.

    명단·근로유형과 변경 이력(schedule_revisions/schedule_audits)은 남긴다(docs/spec.md 5.8).
    """
    count = session.scalar(select(func.count()).select_from(Schedule)) or 0
    session.execute(delete(Schedule))
    session.execute(delete(ScheduleRun))
    return int(count)


def schedule_count() -> int:
    with SessionLocal() as session:
        return int(session.scalar(select(func.count()).select_from(Schedule)) or 0)


def _parse_local_datetime(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.strip())
    except (TypeError, ValueError) as exc:
        raise ValueError("날짜와 시간을 올바르게 입력해 주세요.") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=SEOUL_TZ)
    return parsed.astimezone(timezone.utc)


def _local_input_value(value: str) -> str:
    if not value:
        return ""
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(SEOUL_TZ).strftime("%Y-%m-%dT%H:%M")


def _access_mode(session) -> str:
    stored = _setting_value(session, ACCESS_MODE_KEY)
    if stored in ACCESS_MODE_LABELS:
        return stored
    if _setting_value(session, ACCESS_MANUAL_LOCK_KEY) == "1":
        return ACCESS_MODE_LOCKED
    if _setting_value(session, ACCESS_START_KEY) and _setting_value(session, ACCESS_END_KEY):
        return ACCESS_MODE_WINDOW
    return ACCESS_MODE_ALWAYS


def _stored_utc(text_value: str) -> datetime | None:
    if not text_value:
        return None
    value = datetime.fromisoformat(text_value)
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _evaluate_access(mode: str, start: datetime | None, end: datetime | None, now_utc: datetime) -> tuple[bool, str, str]:
    """입력 상태와 기간으로 (열림 여부, 사유, 안내 문구)를 계산한다. 저장 전에 "저장 후 상태"를 미리 볼 때도 쓴다."""
    if mode == ACCESS_MODE_LOCKED:
        return False, "manual_lock", "관리자가 학생 시간표 입력을 잠갔습니다. 수정이 필요한 경우 담당자에게 문의해 주세요."
    if mode == ACCESS_MODE_WINDOW and start and end:
        if now_utc < start:
            return False, "not_started", f"학생 시간표 입력은 {start.astimezone(SEOUL_TZ).strftime('%m월 %d일 %H:%M')}부터 가능합니다."
        if now_utc > end:
            return False, "ended", "학생 시간표 입력 기간이 종료되었습니다. 수정이 필요한 경우 담당자에게 문의해 주세요."
        return True, "within_window", "학생 시간표를 작성·수정할 수 있습니다."
    return True, "always_open", "학생 시간표를 작성·수정할 수 있습니다."


def _as_utc(now: datetime | None) -> datetime:
    now_utc = now or utcnow()
    return now_utc.replace(tzinfo=timezone.utc) if now_utc.tzinfo is None else now_utc.astimezone(timezone.utc)


def student_access_status(now: datetime | None = None) -> dict:
    now_utc = _as_utc(now)
    with SessionLocal() as session:
        mode = _access_mode(session)
        start_text = _setting_value(session, ACCESS_START_KEY)
        end_text = _setting_value(session, ACCESS_END_KEY)
        term_mode = _term_mode(session)
        term_mode_changed_at = _setting_value(session, TERM_MODE_CHANGED_AT_KEY)

    start, end = _stored_utc(start_text), _stored_utc(end_text)
    if mode == ACCESS_MODE_WINDOW and not (start and end):
        mode = ACCESS_MODE_ALWAYS
    is_open, reason, message = _evaluate_access(mode, start, end, now_utc)

    return {
        "is_open": is_open,
        "reason": reason,
        "message": message,
        "access_mode": mode,
        "access_mode_label": ACCESS_MODE_LABELS[mode],
        # 기간 날짜는 상태와 무관하게 보관된 값을 돌려준다(기간 지정으로 돌아올 때 다시 채우기 위함).
        "start_at": _local_input_value(start_text),
        "end_at": _local_input_value(end_text),
        "manual_lock": mode == ACCESS_MODE_LOCKED,
        "configured": mode == ACCESS_MODE_WINDOW,
        "term_mode": term_mode,
        "term_mode_label": TERM_MODE_LABELS[term_mode],
        "term_mode_changed_at": term_mode_changed_at or None,
    }


def set_student_access(
    access_mode: str | None,
    start_at: str = "",
    end_at: str = "",
    term_mode: str | None = None,
    *,
    confirm_mode_change: bool = False,
    now: datetime | None = None,
) -> dict:
    """학생 입력 상태·기간·근로 모드를 한 번에 저장한다(docs/spec.md 3.2, 5.2).

    - access_mode 생략 시 기간 지정으로 본다(예전 화면·API 호환).
    - 기간 지정은 시작·마감이 모두 필요하다. 다른 상태에서는 날짜를 보냈을 때만 보관값을 바꾼다.
    - 근로 모드 변경은 "저장 전"과 "저장 후"가 모두 열림일 때만 막는다. 잠금을 함께 저장하면 잠근 뒤 모드를 바꾼다.
      모드가 바뀌면 스케줄만 초기화가 같은 트랜잭션에서 실행된다.
    """
    mode = access_mode or ACCESS_MODE_WINDOW
    if mode not in ACCESS_MODE_LABELS:
        raise ValueError("입력 상태는 상시 열림, 기간 지정, 잠금 중 하나여야 합니다.")
    if term_mode is not None and term_mode not in TERM_MODE_LABELS:
        raise ValueError("근로 모드는 학기 또는 방학만 선택할 수 있습니다.")
    start_at, end_at = (start_at or "").strip(), (end_at or "").strip()
    new_start = new_end = None
    if mode == ACCESS_MODE_WINDOW and not (start_at and end_at):
        raise ValueError("기간 지정은 입력 시작과 마감 시간을 모두 입력해야 합니다.")
    if start_at and end_at:
        new_start, new_end = _parse_local_datetime(start_at), _parse_local_datetime(end_at)
        if new_end <= new_start:
            raise ValueError("마감 시간은 시작 시간보다 뒤여야 합니다.")

    now_utc = _as_utc(now)
    before = student_access_status(now_utc)
    current_mode = before["term_mode"]
    mode_changed = term_mode is not None and term_mode != current_mode
    after_open, _, _ = _evaluate_access(mode, new_start, new_end, now_utc)
    if mode_changed and before["is_open"] and after_open:
        raise AccessConflictError(
            "학생 입력이 열려 있는 동안에는 근로 모드를 바꿀 수 없습니다. "
            "입력 상태를 '잠금'으로 함께 바꾸거나 지금이 포함되지 않는 기간을 지정해 주세요."
        )

    cleared = 0
    with SessionLocal() as session:
        if mode_changed:
            pending = int(session.scalar(select(func.count()).select_from(Schedule)) or 0)
            if not confirm_mode_change:
                raise AccessConflictError(
                    f"{TERM_MODE_LABELS[current_mode]} → {TERM_MODE_LABELS[term_mode]}{'으로' if term_mode == 'vacation' else '로'} 바뀌면 "
                    f"제출된 스케줄 {pending}건이 초기화됩니다. 확인 후 다시 저장해 주세요."
                )
        # 입력 상태를 먼저 반영하고(잠금이면 먼저 잠근 뒤) 모드를 바꾼다. 모두 한 트랜잭션이다.
        _set_setting(session, ACCESS_MODE_KEY, mode)
        _set_setting(session, ACCESS_MANUAL_LOCK_KEY, "1" if mode == ACCESS_MODE_LOCKED else "0")
        if new_start and new_end:
            _set_setting(session, ACCESS_START_KEY, new_start.isoformat())
            _set_setting(session, ACCESS_END_KEY, new_end.isoformat())
        if mode_changed:
            # 두 모드는 운영 칸이 달라 기존 제출을 그대로 쓸 수 없으므로 스케줄만 초기화한다(docs/spec.md 5.2).
            cleared = _clear_schedules(session)
            _set_setting(session, TERM_MODE_KEY, term_mode)
            _set_setting(session, TERM_MODE_CHANGED_AT_KEY, utcnow().isoformat())
        session.commit()
    return {**student_access_status(), "mode_changed": mode_changed, "cleared_schedule_count": cleared}


def set_student_access_window(
    start_at: str,
    end_at: str,
    term_mode: str | None = None,
    *,
    confirm_mode_change: bool = False,
) -> dict:
    """예전 호출 호환: 기간 지정으로 저장한다."""
    return set_student_access(ACCESS_MODE_WINDOW, start_at, end_at, term_mode, confirm_mode_change=confirm_mode_change)


def _set_access_mode_only(mode: str) -> dict:
    with SessionLocal() as session:
        _set_setting(session, ACCESS_MODE_KEY, mode)
        _set_setting(session, ACCESS_MANUAL_LOCK_KEY, "1" if mode == ACCESS_MODE_LOCKED else "0")
        session.commit()
    return student_access_status()


def lock_student_access() -> dict:
    """즉시 잠금. 보관된 기간 날짜는 지우지 않는다."""
    return _set_access_mode_only(ACCESS_MODE_LOCKED)


def clear_student_access_window() -> dict:
    """상시 열림으로 전환. 보관된 기간 날짜는 지우지 않는다(다시 기간 지정을 고르면 채워짐)."""
    return _set_access_mode_only(ACCESS_MODE_ALWAYS)


def ping_database() -> None:
    # 외부 핑(/health?db=1)이 DB까지 실제로 쿼리하게 해서 Supabase Free 프로젝트의 장기 미사용 일시정지를 막습니다.
    # 연결이나 쿼리가 실패하면 예외를 그대로 올려 호출한 쪽에서 503으로 바꿉니다.
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))


def init_database() -> None:
    # 운영 배포에서는 학생 명단을 코드/CSV에서 자동 주입하지 않습니다.
    # 최초 DB는 비어 있고, 관리자가 웹 화면에서 학생을 등록한 뒤 로그인할 수 있습니다.
    Base.metadata.create_all(engine)


def _read_csv_rows() -> list[dict[str, str]]:
    if not USERS_CSV.exists():
        return []
    with USERS_CSV.open("r", encoding="utf-8-sig", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def sync_students(rows: Iterable[dict[str, str]], deactivate_missing: bool = False) -> int:
    normalized: list[dict[str, str | bool]] = []
    seen: set[str] = set()
    for row in rows:
        name = str(row.get("name", "")).strip()
        student_no = str(row.get("student_no", "")).strip()
        work_type = str(row.get("work_type", "")).strip().upper()
        active_text = str(row.get("active", "1")).strip().lower()
        active = active_text not in {"0", "false", "n", "no"}
        if not name or not student_no:
            continue
        if student_no in seen:
            raise ValueError(f"중복 학번: {student_no}")
        if work_type not in {"", "A", "B"}:
            raise ValueError(f"근로유형은 A, B 또는 빈 값만 가능합니다: {student_no}")
        seen.add(student_no)
        normalized.append({"name": name, "student_no": student_no, "work_type": work_type, "active": active})

    with SessionLocal() as session:
        if deactivate_missing:
            for student in session.scalars(select(Student)).all():
                student.active = False
        for row in normalized:
            student = session.scalar(select(Student).where(Student.student_no == row["student_no"]))
            if student is None:
                student = Student(**row)
                session.add(student)
            else:
                student.name = str(row["name"])
                student.work_type = str(row["work_type"])
                student.active = bool(row["active"])
        # 명단이 바뀌면 기존 자동배정 결과는 더 이상 최신 상태가 아니므로 폐기합니다.
        session.execute(delete(ScheduleRun))
        session.commit()
    return len(normalized)


def sync_students_from_csv() -> int:
    # 더미학생이 재시작 시 비활성화되지 않도록, 초기 CSV 동기화는 기존 학생을 유지한다.
    return sync_students(_read_csv_rows(), deactivate_missing=False)


def authenticate_student(name: str, student_no: str) -> Student | None:
    with SessionLocal() as session:
        return session.scalar(
            select(Student).where(
                Student.name == name.strip(),
                Student.student_no == student_no.strip(),
                Student.active.is_(True),
            )
        )


def get_student(student_id: int) -> Student | None:
    with SessionLocal() as session:
        return session.get(Student, student_id)


def get_student_schedule(student_id: int) -> dict | None:
    with SessionLocal() as session:
        row = session.scalar(select(Schedule).where(Schedule.student_id == student_id))
        if row is None:
            return None
        return {
            # 예전 21시 칸 등 그리드 밖 값은 버리고, 현재 모드의 운영 안 함 칸은 closed로 맞춰서 돌려준다.
            "schedule": normalize_schedule(json.loads(row.schedule_json), _term_mode(session)),
            "state": row.state,
            "saved_at": row.saved_at.isoformat(),
            "submitted_at": row.submitted_at.isoformat() if row.submitted_at else None,
        }


def save_student_schedule(
    student_id: int,
    schedule: dict,
    state: str,
    *,
    actor_type: str = "student",
    actor_id: str = "",
) -> dict:
    now = utcnow()
    with SessionLocal() as session:
        row = session.scalar(select(Schedule).where(Schedule.student_id == student_id))
        if row is None:
            row = Schedule(
                student_id=student_id,
                schedule_json=json.dumps(schedule, ensure_ascii=False),
                state=state,
                saved_at=now,
                submitted_at=now if state == "submitted" else None,
            )
            session.add(row)
        else:
            row.schedule_json = json.dumps(schedule, ensure_ascii=False)
            row.state = state
            row.saved_at = now
            if state == "submitted":
                row.submitted_at = now
        serialized = json.dumps(schedule, ensure_ascii=False)
        session.add(
            ScheduleRevision(
                student_id=student_id,
                schedule_json=serialized,
                state=state,
                created_at=now,
            )
        )
        session.add(
            ScheduleAudit(
                student_id=student_id,
                actor_type=actor_type,
                actor_id=actor_id,
                state=state,
                schedule_json=serialized,
                created_at=now,
            )
        )
        # 학생 또는 관리자가 제출내용을 바꾸면 이전 자동배정 결과는 무효화합니다.
        session.execute(delete(ScheduleRun))
        session.commit()
        return {
            "state": row.state,
            "saved_at": row.saved_at.isoformat(),
            "submitted_at": row.submitted_at.isoformat() if row.submitted_at else None,
        }


def admin_students() -> list[dict]:
    with SessionLocal() as session:
        students = session.scalars(select(Student).order_by(Student.active.desc(), Student.name, Student.student_no)).all()
        result = []
        for student in students:
            schedule = session.scalar(select(Schedule).where(Schedule.student_id == student.id))
            result.append({
                "id": student.id,
                "name": student.name,
                "student_no": student.student_no,
                "work_type": student.work_type,
                "active": student.active,
                "state": schedule.state if schedule else "not_started",
                "saved_at": schedule.saved_at.isoformat() if schedule else None,
                "submitted_at": schedule.submitted_at.isoformat() if schedule and schedule.submitted_at else None,
            })
        return result


def active_student_count() -> int:
    with SessionLocal() as session:
        return len(session.scalars(select(Student).where(Student.active.is_(True))).all())


def create_student(name: str, student_no: str, work_type: str = "", active: bool = True) -> int:
    name = name.strip()
    student_no = student_no.strip()
    work_type = work_type.strip().upper()
    if not name or not student_no:
        raise ValueError("이름과 학번을 모두 입력해 주세요.")
    if work_type not in {"", "A", "B"}:
        raise ValueError("근로유형은 A, B 또는 미지정만 가능합니다.")
    with SessionLocal() as session:
        if session.scalar(select(Student).where(Student.student_no == student_no)) is not None:
            raise ValueError("이미 등록된 학번입니다.")
        student = Student(name=name, student_no=student_no, work_type=work_type, active=active)
        session.add(student)
        session.execute(delete(ScheduleRun))
        session.commit()
        session.refresh(student)
        return student.id


def update_student(student_id: int, name: str, student_no: str, work_type: str, active: bool) -> None:
    name = name.strip()
    student_no = student_no.strip()
    work_type = work_type.strip().upper()
    if not name or not student_no:
        raise ValueError("이름과 학번을 모두 입력해 주세요.")
    if work_type not in {"", "A", "B"}:
        raise ValueError("근로유형은 A, B 또는 미지정만 가능합니다.")
    with SessionLocal() as session:
        student = session.get(Student, student_id)
        if student is None:
            raise ValueError("학생을 찾을 수 없습니다.")
        duplicate = session.scalar(select(Student).where(Student.student_no == student_no, Student.id != student_id))
        if duplicate is not None:
            raise ValueError("이미 다른 학생이 사용 중인 학번입니다.")
        student.name = name
        student.student_no = student_no
        student.work_type = work_type
        student.active = active
        session.execute(delete(ScheduleRun))
        session.commit()


def schedule_generation_readiness() -> dict:
    with SessionLocal() as session:
        students = session.scalars(select(Student).where(Student.active.is_(True)).order_by(Student.name)).all()
        not_submitted: list[str] = []
        untyped: list[str] = []
        for student in students:
            schedule = session.scalar(select(Schedule).where(Schedule.student_id == student.id))
            if schedule is None or schedule.state != "submitted":
                not_submitted.append(student.name)
            if student.work_type not in {"A", "B"}:
                untyped.append(student.name)
        return {
            "active_count": len(students),
            "submitted_count": len(students) - len(not_submitted),
            "not_submitted": not_submitted,
            "untyped": untyped,
            "ready": bool(students) and not not_submitted and not untyped,
        }


def update_work_type(student_id: int, work_type: str) -> None:
    work_type = work_type.strip().upper()
    if work_type not in {"", "A", "B"}:
        raise ValueError("근로유형은 A, B 또는 미지정만 가능합니다.")
    with SessionLocal() as session:
        student = session.get(Student, student_id)
        if student is None:
            raise ValueError("학생을 찾을 수 없습니다.")
        student.work_type = work_type
        session.execute(delete(ScheduleRun))
        session.commit()


def _dummy_schedule(
    seed: int,
    work_type: str,
    global_first_counts: dict[tuple[str, int], int],
    mode: str = DEFAULT_TERM_MODE,
) -> dict:
    """실제 제출 패턴에 가까운 더미 시간표를 만든다.

    A형은 1순위 14~20시간, B형은 7~10시간을 만들고, 1순위가 특정 시간에 몰리지
    않도록 현재 전역 1순위 인원이 적은 시간부터 우선 선택한다. 2·3순위도 연속
    가능시간 4시간 제한을 넘지 않도록 추가한다.
    """
    rng = random.Random(seed)
    schedule = default_schedule(mode)
    active_slots = [(day, hour) for day in DAYS for hour in active_hours(day, mode)]

    # 먼저 소수의 수업/절대불가능 시간을 만든다.
    shuffled = list(active_slots)
    rng.shuffle(shuffled)
    class_count = 5 if work_type == "A" else 7
    impossible_count = 3 if work_type == "A" else 4
    for day, hour in shuffled[:class_count]:
        schedule[day][str(hour)] = "class"
    for day, hour in shuffled[class_count:class_count + impossible_count]:
        if schedule[day][str(hour)] == "unselected":
            schedule[day][str(hour)] = "impossible"

    target = rng.randint(14, 20) if work_type == "A" else rng.randint(7, 10)
    chosen: set[tuple[str, int]] = set()

    def can_add_work(day: str, hour: int) -> bool:
        day_hours = sorted(h for d, h in chosen if d == day)
        test = sorted(set(day_hours + [hour]))
        if len(test) > 8:
            return False
        current = maximum = 0
        previous = None
        for value in test:
            if previous is not None and value == previous + 1:
                current += 1
            else:
                current = 1
            maximum = max(maximum, current)
            previous = value
        return maximum <= 4

    # 실제 근무표처럼 2시간 연속 블록을 우선 만들면서 시간대별 인원도 고르게 분산한다.
    block_candidates = []
    for day in DAYS:
        day_active = active_hours(day, mode)
        for hour in day_active[:-1]:
            if hour + 1 not in day_active:
                continue
            if schedule[day][str(hour)] != "unselected" or schedule[day][str(hour + 1)] != "unselected":
                continue
            balance = global_first_counts.get((day, hour), 0) + global_first_counts.get((day, hour + 1), 0)
            block_candidates.append((balance + rng.random(), day, hour))
    block_candidates.sort(key=lambda item: item[0])

    pair_target = target // 2
    pairs_added = 0
    for _, day, hour in block_candidates:
        if pairs_added >= pair_target:
            break
        if (day, hour) in chosen or (day, hour + 1) in chosen:
            continue
        if can_add_work(day, hour):
            chosen.add((day, hour))
            # 두 번째 칸까지 넣었을 때 연속 4시간 제한을 다시 확인한다.
            if can_add_work(day, hour + 1):
                chosen.add((day, hour + 1))
                schedule[day][str(hour)] = "first"
                schedule[day][str(hour + 1)] = "first"
                global_first_counts[(day, hour)] = global_first_counts.get((day, hour), 0) + 1
                global_first_counts[(day, hour + 1)] = global_first_counts.get((day, hour + 1), 0) + 1
                pairs_added += 1
            else:
                chosen.remove((day, hour))

    # 목표 시간이 홀수이거나 일부 블록을 만들지 못한 경우 균형이 가장 좋은 단일 시간을 채운다.
    candidates = [slot for slot in active_slots if schedule[slot[0]][str(slot[1])] == "unselected" and slot not in chosen]
    candidates.sort(key=lambda slot: (global_first_counts.get(slot, 0), rng.random()))
    for day, hour in candidates:
        if len(chosen) >= target:
            break
        if can_add_work(day, hour):
            chosen.add((day, hour))
            schedule[day][str(hour)] = "first"
            global_first_counts[(day, hour)] = global_first_counts.get((day, hour), 0) + 1

    # 2·3순위는 예비 시간으로 넉넉하게 주되 연속 가능시간 4시간 규칙은 유지한다.
    def max_consecutive_if(day: str, hour: int, status: str) -> int:
        current = maximum = 0
        for h in HOURS:
            value = status if h == hour else schedule[day][str(h)]
            if value in {"first", "second", "third"}:
                current += 1
                maximum = max(maximum, current)
            else:
                current = 0
        return maximum

    remaining = [slot for slot in active_slots if schedule[slot[0]][str(slot[1])] == "unselected"]
    rng.shuffle(remaining)
    for day, hour in remaining:
        r = rng.random()
        if r < 0.34:
            status = "second"
        elif r < 0.56:
            status = "third"
        else:
            continue
        if max_consecutive_if(day, hour, status) <= 4:
            schedule[day][str(hour)] = status

    return schedule


def generate_dummy_students(total: int = 40) -> int:
    if total < 6 or total > 50:
        raise ValueError("더미 학생 수는 6명 이상 50명 이하로 생성할 수 있습니다.")
    # 공개 소스/배포본에는 실제 학생정보를 넣지 않고 완전한 가상 계정만 생성합니다.
    rows = []
    for index in range(total):
        name = f"더미학생{index + 1:02d}"
        student_no = f"DUMMY{index + 1:03d}"
        rows.append({
            "name": name,
            "student_no": student_no,
            "work_type": "A" if index % 2 == 0 else "B",
            "active": "1",
        })
    sync_students(rows, deactivate_missing=True)

    with SessionLocal() as session:
        students = session.scalars(select(Student).where(Student.active.is_(True)).order_by(Student.student_no)).all()
        session.execute(delete(ScheduleRun))
        now = utcnow()
        mode = _term_mode(session)
        global_first_counts: dict[tuple[str, int], int] = {}
        for index, student in enumerate(students):
            schedule_data = _dummy_schedule(
                seed=20260808 + index * 137,
                work_type=student.work_type or "B",
                global_first_counts=global_first_counts,
                mode=mode,
            )
            schedule = session.scalar(select(Schedule).where(Schedule.student_id == student.id))
            if schedule is None:
                schedule = Schedule(
                    student_id=student.id,
                    schedule_json=json.dumps(schedule_data, ensure_ascii=False),
                    state="submitted",
                    saved_at=now,
                    submitted_at=now,
                )
                session.add(schedule)
            else:
                schedule.schedule_json = json.dumps(schedule_data, ensure_ascii=False)
                schedule.state = "submitted"
                schedule.saved_at = now
                schedule.submitted_at = now
            session.add(ScheduleRevision(
                student_id=student.id,
                schedule_json=json.dumps(schedule_data, ensure_ascii=False),
                state="submitted",
                created_at=now,
            ))
        session.commit()
    return total

def scheduler_students() -> list[dict]:
    """자동배정에는 활성 + 최종제출 + 유형확정 학생만 전달합니다."""
    with SessionLocal() as session:
        students = session.scalars(select(Student).where(Student.active.is_(True)).order_by(Student.name)).all()
        mode = _term_mode(session)
        result = []
        for student in students:
            schedule = session.scalar(select(Schedule).where(Schedule.student_id == student.id))
            if schedule is None or schedule.state != "submitted" or student.work_type not in {"A", "B"}:
                continue
            result.append({
                "id": student.id,
                "name": student.name,
                "student_no": student.student_no,
                "work_type": student.work_type,
                "schedule": normalize_schedule(json.loads(schedule.schedule_json), mode),
            })
        return result


def save_schedule_run(data: dict) -> dict:
    now = utcnow()
    with SessionLocal() as session:
        row = ScheduleRun(
            full_schedule_json=json.dumps(data["full_schedule"], ensure_ascii=False),
            desk_schedule_json=json.dumps(data["desk_schedule"], ensure_ascii=False),
            student_summary_json=json.dumps(data.get("student_summary", []), ensure_ascii=False),
            summary_json=json.dumps(data.get("summary", {}), ensure_ascii=False),
            created_at=now,
        )
        session.add(row)
        session.commit()
        session.refresh(row)
        return {"id": row.id, "created_at": row.created_at.isoformat(), **data}


def latest_schedule_run() -> dict | None:
    with SessionLocal() as session:
        row = session.scalar(select(ScheduleRun).order_by(ScheduleRun.id.desc()))
        if row is None:
            return None
        return {
            "id": row.id,
            "created_at": row.created_at.isoformat(),
            "full_schedule": json.loads(row.full_schedule_json),
            "desk_schedule": json.loads(row.desk_schedule_json),
            "student_summary": json.loads(row.student_summary_json),
            "summary": json.loads(row.summary_json),
        }


# ---------------------------------------------------------------------------
# 관리자 초기화(docs/spec.md 5.8)
# ---------------------------------------------------------------------------


def _parse_utc(value: str) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _table_count(session, model) -> int:
    return int(session.scalar(select(func.count()).select_from(model)) or 0)


def _backup_valid_until(session) -> datetime | None:
    backup_at = _parse_utc(_setting_value(session, LAST_BACKUP_AT_KEY))
    return backup_at + timedelta(minutes=RESET_BACKUP_VALID_MINUTES) if backup_at else None


def reset_status(now: datetime | None = None) -> dict:
    """데이터 백업 및 초기화 화면용: 현재 데이터 건수, 마지막 백업·초기화 기록, 전체 초기화 가능 여부."""
    now_utc = now or utcnow()
    with SessionLocal() as session:
        valid_until = _backup_valid_until(session)
        last_reset_kind = _setting_value(session, LAST_RESET_KIND_KEY)
        status = {
            "counts": {
                "students": _table_count(session, Student),
                "schedules": _table_count(session, Schedule),
                "schedule_revisions": _table_count(session, ScheduleRevision),
                "schedule_audits": _table_count(session, ScheduleAudit),
                "schedule_runs": _table_count(session, ScheduleRun),
            },
            "last_backup_at": _setting_value(session, LAST_BACKUP_AT_KEY) or None,
            "last_backup_by": _setting_value(session, LAST_BACKUP_BY_KEY) or None,
            "backup_valid_until": valid_until.isoformat() if valid_until else None,
            "backup_valid": bool(valid_until and now_utc <= valid_until),
            "backup_valid_minutes": RESET_BACKUP_VALID_MINUTES,
            "last_reset_at": _setting_value(session, LAST_RESET_AT_KEY) or None,
            "last_reset_kind": last_reset_kind or None,
            "last_reset_kind_label": RESET_KIND_LABELS.get(last_reset_kind),
            "last_reset_by": _setting_value(session, LAST_RESET_BY_KEY) or None,
            "confirm_texts": dict(RESET_CONFIRM_TEXTS),
        }
    access = student_access_status(now_utc)
    status["student_access_open"] = access["is_open"]
    status["term_mode"] = access["term_mode"]
    return status


def build_reset_backup(admin_id: str) -> dict:
    """전체 초기화 전 백업: 학생 명단 + 학생별 최신 스케줄 + 최신 생성 결과.

    백업을 만든 시각·관리자를 system_settings에 기록하고, 그 뒤 일정 시간 안에서만 전체 초기화를 허용한다.
    변경 이력(revisions/audits)은 포함하지 않는다(docs/spec.md 5.8).
    """
    now = utcnow()
    with SessionLocal() as session:
        students = session.scalars(select(Student).order_by(Student.id)).all()
        schedules = {row.student_id: row for row in session.scalars(select(Schedule)).all()}
        mode = _term_mode(session)
        students_data = []
        for student in students:
            schedule = schedules.get(student.id)
            students_data.append({
                "name": student.name,
                "student_no": student.student_no,
                "work_type": student.work_type,
                "active": student.active,
                "schedule": None if schedule is None else {
                    "state": schedule.state,
                    "saved_at": schedule.saved_at.isoformat(),
                    "submitted_at": schedule.submitted_at.isoformat() if schedule.submitted_at else None,
                    "schedule": json.loads(schedule.schedule_json),
                },
            })
        _set_setting(session, LAST_BACKUP_AT_KEY, now.isoformat())
        _set_setting(session, LAST_BACKUP_BY_KEY, admin_id)
        session.commit()
    return {
        "backup_version": 1,
        "created_at": now.isoformat(),
        "created_by": admin_id,
        "term_mode": mode,
        "term_mode_label": TERM_MODE_LABELS[mode],
        "student_count": len(students_data),
        "schedule_count": len(schedules),
        "students": students_data,
        "latest_schedule_run": latest_schedule_run(),
    }


def _check_reset_allowed(kind: str, confirm_text: str) -> None:
    if student_access_status()["is_open"]:
        raise AccessConflictError(
            "학생 입력이 열려 있는 동안에는 초기화할 수 없습니다. "
            "먼저 '지금 학생 로그인 잠금'으로 잠근 뒤 실행해 주세요."
        )
    expected = RESET_CONFIRM_TEXTS[kind]
    if (confirm_text or "").strip() != expected:
        raise ValueError(f"확인 문구가 일치하지 않습니다. '{expected}'를 정확히 입력해 주세요.")


def _record_reset(session, kind: str, admin_id: str, now: datetime) -> None:
    _set_setting(session, LAST_RESET_AT_KEY, now.isoformat())
    _set_setting(session, LAST_RESET_KIND_KEY, kind)
    _set_setting(session, LAST_RESET_BY_KEY, admin_id)


def reset_schedules_only(confirm_text: str, admin_id: str) -> dict:
    """스케줄만 초기화: schedules·schedule_runs만 지우고 명단과 변경 이력은 남긴다."""
    _check_reset_allowed(RESET_KIND_SCHEDULES, confirm_text)
    now = utcnow()
    with SessionLocal() as session:
        run_count = _table_count(session, ScheduleRun)
        cleared = _clear_schedules(session)
        _record_reset(session, RESET_KIND_SCHEDULES, admin_id, now)
        session.commit()
    return {
        "kind": RESET_KIND_SCHEDULES,
        "deleted": {"schedules": cleared, "schedule_runs": run_count},
        "reset_at": now.isoformat(),
    }


def reset_students_and_schedules(confirm_text: str, admin_id: str, now: datetime | None = None) -> dict:
    """학생+스케줄 초기화: 학생과 연결된 기록 전부를 한 트랜잭션에서 지운다.

    직전 백업(기본 10분 이내)이 있어야 하며, 실행하면 그 백업 기록은 소모된다(같은 백업으로 두 번 실행 불가).
    입력기간·근로 모드 설정(system_settings)과 관리자 계정은 유지한다.
    """
    _check_reset_allowed(RESET_KIND_ALL, confirm_text)
    now_utc = now or utcnow()
    with SessionLocal() as session:
        valid_until = _backup_valid_until(session)
        if valid_until is None or now_utc > valid_until:
            raise AccessConflictError(
                f"전체 초기화 전에 백업을 내려받아 주세요. 백업 후 {RESET_BACKUP_VALID_MINUTES}분 안에만 실행할 수 있습니다."
            )
        deleted = {
            "schedule_audits": _table_count(session, ScheduleAudit),
            "schedule_revisions": _table_count(session, ScheduleRevision),
            "schedules": _table_count(session, Schedule),
            "schedule_runs": _table_count(session, ScheduleRun),
            "students": _table_count(session, Student),
        }
        # FK 순서: audits → revisions → schedules → runs → students (docs/spec.md 5.8)
        session.execute(delete(ScheduleAudit))
        session.execute(delete(ScheduleRevision))
        session.execute(delete(Schedule))
        session.execute(delete(ScheduleRun))
        session.execute(delete(Student))
        _set_setting(session, LAST_BACKUP_AT_KEY, "")
        _record_reset(session, RESET_KIND_ALL, admin_id, now_utc)
        session.commit()
    return {"kind": RESET_KIND_ALL, "deleted": deleted, "reset_at": now_utc.isoformat()}
