(() => {
  const cfg = window.ADMIN_SCHEDULE_CONFIG;
  const toast = document.getElementById("toast");
  const selectedTwoPersonSlots = new Set();
  let latestReadiness = null;
  let latestStudentAccess = null;
  // 세그먼트에서 고른 모드. 저장 버튼을 눌러야 서버에 반영된다.
  let currentTermMode = cfg.termMode;
  let pendingTermMode = cfg.termMode;
  let currentScheduleStudentId = null;
  let currentScheduleRecord = null;
  let currentAdminSchedule = null;
  let currentAdminScheduleBackup = null;
  let adminScheduleEditing = false;
  let adminScheduleBrush = "first";

  const showToast = (message, error = false) => {
    toast.textContent = message;
    toast.className = `toast show${error ? " error" : ""}`;
    clearTimeout(showToast.timer);
    showToast.timer = setTimeout(() => toast.className = "toast", 3600);
  };
  const escapeHtml = value => String(value ?? "").replace(/[&<>'"]/g, char => ({"&":"&amp;","<":"&lt;",">":"&gt;","'":"&#39;",'"':"&quot;"}[char]));
  const fmt = value => value ? new Date(value).toLocaleString("ko-KR") : "-";
  // 명단 표는 열이 많아 "12.08 04:43"(서울 기준)처럼 짧게 보여 주고, 전체 시각은 마우스를 올리면 보인다.
  const shortTimeFormat = new Intl.DateTimeFormat("ko-KR", {timeZone:"Asia/Seoul", month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", hourCycle:"h23"});
  const fmtShort = value => {
    if (!value) return "-";
    const parts = Object.fromEntries(shortTimeFormat.formatToParts(new Date(value)).map(part => [part.type, part.value]));
    return `${parts.month}.${parts.day} ${parts.hour}:${parts.minute}`;
  };
  const stateLabel = {not_started:"미작성", draft:"임시저장", submitted:"최종 제출"};

  const statusLabel = status => cfg.statusMeta?.[status]?.label || status;
  const statusStyle = status => {
    const item = cfg.statusMeta?.[status] || {};
    return `background:${item.color || "#eef1f5"};color:${item.text || "#526174"}`;
  };

  const termModeLabel = mode => cfg.termModeLabels?.[mode] || mode;
  // 한국어 조사: 방학'으로' / 학기'로'
  const termModeWithParticle = mode => `${termModeLabel(mode)}${mode === "vacation" ? "으로" : "로"}`;

  // 학생 입력 상태(상시 열림/기간 지정/잠금). 화면에서 고른 값이며, 저장 전까지 서버 값(latestStudentAccess)과 다를 수 있다.
  let pendingAccessMode = null;
  const accessModeLabel = mode => cfg.accessModeLabels?.[mode] || mode;

  // 저장하면 학생 입력이 열려 있게 되는지(서버 _evaluate_access와 같은 규칙). 기간 날짜가 비어 있으면 판단 불가 → 열림으로 본다.
  function pendingAccessWouldBeOpen() {
    if (pendingAccessMode === "locked") return false;
    if (pendingAccessMode !== "window") return true;
    const startAt = document.getElementById("studentAccessStart").value;
    const endAt = document.getElementById("studentAccessEnd").value;
    if (!startAt || !endAt) return true;
    const now = Date.now();
    return new Date(startAt).getTime() <= now && now <= new Date(endAt).getTime();
  }

  // 근로 모드는 "지금 열림"이고 "저장 후에도 열림"일 때만 바꿀 수 없다(docs/spec.md 5.2).
  function termModeChangeBlocked() {
    return Boolean(latestStudentAccess?.is_open) && pendingAccessWouldBeOpen();
  }

  function accessFormDirty() {
    if (!latestStudentAccess) return false;
    if (pendingTermMode !== currentTermMode) return true;
    if (pendingAccessMode !== latestStudentAccess.access_mode) return true;
    if (pendingAccessMode !== "window") return false;
    return document.getElementById("studentAccessStart").value !== (latestStudentAccess.start_at || "")
      || document.getElementById("studentAccessEnd").value !== (latestStudentAccess.end_at || "");
  }

  function renderAccessForm() {
    document.querySelectorAll("#accessModeSegment button").forEach(button => {
      const active = button.dataset.accessMode === pendingAccessMode;
      button.classList.toggle("active", active);
      button.setAttribute("aria-checked", active ? "true" : "false");
    });
    const fields = document.getElementById("accessWindowFields");
    if (fields) fields.hidden = pendingAccessMode !== "window";
    renderTermModeSegment();
    const dirtyHint = document.getElementById("accessDirtyHint");
    if (dirtyHint) dirtyHint.hidden = !accessFormDirty();
  }

  function renderTermModeSegment() {
    const blocked = termModeChangeBlocked();
    // 막힌 조합이 되면 고른 모드를 현재 모드로 되돌린다.
    if (blocked) pendingTermMode = currentTermMode;
    document.querySelectorAll("#termModeSegment button").forEach(button => {
      const active = button.dataset.mode === pendingTermMode;
      button.classList.toggle("active", active);
      button.setAttribute("aria-checked", active ? "true" : "false");
      button.disabled = blocked && !active;
    });
    const hint = document.getElementById("termModeHint");
    if (hint) {
      const changing = pendingTermMode !== currentTermMode;
      hint.hidden = !(changing || blocked);
      hint.textContent = blocked
        ? "학생 입력이 열려 있어 변경 불가 · 잠금을 함께 선택하면 바꿀 수 있습니다"
        : (changing ? `저장 시 ${termModeWithParticle(pendingTermMode)} 변경(스케줄 초기화)` : "");
    }
    const dirtyHint = document.getElementById("accessDirtyHint");
    if (dirtyHint) dirtyHint.hidden = !accessFormDirty();
  }

  function applyTermMode(mode) {
    currentTermMode = mode;
    pendingTermMode = mode;
    renderTermModeSegment();
    const chip = document.getElementById("termModeChip");
    if (chip) {
      chip.className = `mode-chip ${mode}`;
      chip.textContent = termModeLabel(mode);
    }
    const deskLabel = document.getElementById("deskTermModeLabel");
    if (deskLabel) deskLabel.textContent = termModeLabel(mode);
    // 데스크 2인 설정 그리드의 운영 칸을 현재 모드 기준으로 다시 닫고 연다.
    const activeHours = cfg.termModeActiveHours?.[mode] || {};
    document.querySelectorAll(".desk-count-cell").forEach(button => {
      const open = (activeHours[button.dataset.day] || []).includes(Number(button.dataset.hour));
      button.classList.toggle("closed", !open);
      button.disabled = !open;
      if (!open) {
        selectedTwoPersonSlots.delete(`${button.dataset.day}:${button.dataset.hour}`);
        button.classList.remove("selected");
        button.textContent = "운영 안\u00a0함"; // 좁은 칸에서 "운영 / 안 함"으로 줄바꿈되게
      }
    });
    renderTwoPersonGrid();
  }

  function renderStudentAccess(access) {
    // 관리자가 고르는 중인(저장 전) 입력 상태·날짜는 팝업 열기 등으로 다시 그려도 덮어쓰지 않는다.
    const keepForm = accessFormDirty();
    latestStudentAccess = access;
    if (access.term_mode && access.term_mode !== currentTermMode) applyTermMode(access.term_mode);
    const badge = document.getElementById("studentAccessBadge");
    const desc = document.getElementById("studentAccessDescription");
    const start = document.getElementById("studentAccessStart");
    const end = document.getElementById("studentAccessEnd");
    // 서버에 보관된 날짜는 상태와 무관하게 채운다(잠금·상시 열림에서 기간 지정으로 돌아와도 그대로).
    if (!keepForm) {
      if (start && document.activeElement !== start) start.value = access.start_at || "";
      if (end && document.activeElement !== end) end.value = access.end_at || "";
      if (access.access_mode) pendingAccessMode = access.access_mode;
    }
    if (badge) {
      badge.className = `access-status-badge ${access.is_open ? "open" : "locked"}`;
      badge.textContent = access.is_open ? "학생 로그인 가능" : "학생 로그인 잠금";
    }
    if (desc) {
      const range = access.access_mode === "window" && access.start_at && access.end_at
        ? ` (${access.start_at.replace("T", " ")} ~ ${access.end_at.replace("T", " ")})`
        : "";
      desc.textContent = `${access.access_mode_label || ""}${range} · ${access.message}`;
    }
    renderAccessForm();
    renderResetZone();
    renderGenerateLock();
    const popupBadge = document.getElementById("studentScheduleAccessBadge");
    const editButton = document.getElementById("adminEditScheduleButton");
    const editNotice = document.getElementById("adminScheduleEditNotice");
    if (popupBadge) {
      popupBadge.className = `access-status-badge small ${access.is_open ? "open" : "locked"}`;
      popupBadge.textContent = access.is_open ? "학생 입력 중" : "학생 입력 잠금";
    }
    if (editButton) editButton.disabled = access.is_open;
    if (editNotice) editNotice.textContent = access.is_open
      ? "학생 입력기간 중에는 충돌 방지를 위해 관리자 수정이 잠겨 있습니다."
      : "학생 입력이 잠긴 상태입니다. 관리자만 이 시간표를 수정할 수 있습니다.";
  }

  // 시간표 작성은 학생 입력이 닫혀 있을 때만 가능하다(서버도 409로 막음).
  function generationLocked() { return Boolean(latestStudentAccess?.is_open); }
  function renderGenerateLock() {
    const locked = generationLocked();
    const notice = document.getElementById("generateLockNotice");
    if (notice) notice.hidden = !locked;
    for (const id of ["generateFullButton", "generateDeskButton"]) {
      const button = document.getElementById(id);
      if (button && !button.dataset.busy) button.disabled = locked;
    }
  }

  async function loadStudentAccess() {
    const response = await fetch("/api/admin/student-access");
    if (!response.ok) return;
    renderStudentAccess(await response.json());
  }

  function renderReadiness(readiness) {
    latestReadiness = readiness;
    const box = document.getElementById("rosterReadiness");
    if (!readiness || readiness.active_count === 0) {
      box.innerHTML = '<div class="alert warning"><strong>등록된 근로학생이 없습니다.</strong><br>학생을 직접 추가하거나 CSV 명단을 업로드하면 해당 학생부터 로그인이 가능합니다.</div>';
      return;
    }
    if (readiness.ready) {
      box.innerHTML = `<div class="alert success"><strong>자동배정 준비 완료</strong> · 활성 학생 ${readiness.active_count}명 전원이 최종 제출했습니다.</div>`;
      return;
    }
    const items = [];
    if (readiness.not_submitted?.length) {
      const sample = readiness.not_submitted.slice(0, 8).map(escapeHtml).join(", ");
      items.push(`최종 미제출 ${readiness.not_submitted.length}명${sample ? ` · ${sample}${readiness.not_submitted.length > 8 ? " 외" : ""}` : ""}`);
    }
    if (readiness.untyped?.length) items.push(`근로유형 미지정 ${readiness.untyped.length}명`);
    box.innerHTML = `<div class="alert warning"><strong>전체 시간표 생성 전 확인</strong><ul>${items.map(item => `<li>${item}</li>`).join("")}</ul><p>활성 학생 전원이 최종 제출해야 전체 시간표를 생성할 수 있습니다.</p></div>`;
  }

  async function loadStudents() {
    const response = await fetch("/api/admin/students");
    if (!response.ok) { location.href = "/"; return; }
    const {students, readiness} = await response.json();
    const activeStudents = students.filter(student => student.active);
    const submitted = activeStudents.filter(student => student.state === "submitted").length;
    const draft = activeStudents.filter(student => student.state === "draft").length;
    const inactive = students.length - activeStudents.length;
    document.getElementById("adminMetrics").innerHTML = `
      <div class="metric"><span>등록 학생</span><strong>${students.length}명</strong><small>활성 ${activeStudents.length}명 · 비활성 ${inactive}명</small></div>
      <div class="metric"><span>최종 제출</span><strong>${submitted}/${activeStudents.length}명</strong><small>임시저장 ${draft}명</small></div>
      <div class="metric"><span>자동배정</span><strong>${readiness?.ready ? "준비 완료" : "대기"}</strong><small>${readiness?.ready ? "전원 제출 완료" : "전원 최종제출 필요"}</small></div>`;
    renderReadiness(readiness);

    const tbody = document.getElementById("studentRows");
    if (!students.length) {
      tbody.innerHTML = '<tr><td colspan="9" class="empty-result">등록된 학생이 없습니다. 위에서 학생을 추가하거나 CSV를 업로드해 주세요.</td></tr>';
      return;
    }
    tbody.innerHTML = students.map(student => `
      <tr class="${student.active ? "" : "inactive-row"}" data-student-id="${student.id}">
        <td><input class="student-name" type="text" maxlength="80" value="${escapeHtml(student.name)}"></td>
        <td><input class="student-no" type="text" maxlength="30" value="${escapeHtml(student.student_no)}"></td>
        <td><select class="student-work-type">
          <option value="" ${!student.work_type ? "selected" : ""}>미지정</option>
          <option value="A" ${student.work_type === "A" ? "selected" : ""}>A형</option>
          <option value="B" ${student.work_type === "B" ? "selected" : ""}>B형</option>
        </select></td>
        <td><select class="student-active">
          <option value="true" ${student.active ? "selected" : ""}>활성</option>
          <option value="false" ${!student.active ? "selected" : ""}>비활성</option>
        </select></td>
        <td><span class="status-pill ${student.state}">${stateLabel[student.state] || student.state}</span></td>
        <td class="roster-time" title="${escapeHtml(fmt(student.saved_at))}">${fmtShort(student.saved_at)}</td>
        <td class="roster-time" title="${escapeHtml(fmt(student.submitted_at))}">${fmtShort(student.submitted_at)}</td>
        <td><button class="btn primary small view-student-schedule" type="button">${student.state === "not_started" ? "시간표 작성" : "시간표 보기"}</button></td>
        <td><button class="btn secondary small save-student" type="button">수정 저장</button></td>
      </tr>`).join("");

    // 행의 이름·학번·유형·활성 값은 "수정 저장"을 눌러야 서버에 반영된다.
    // 저장 전 값이 달라지면 행과 버튼을 강조해 저장이 필요하다는 것을 보여 준다.
    tbody.querySelectorAll("tr[data-student-id]").forEach(row => {
      const fields = [".student-name", ".student-no", ".student-work-type", ".student-active"].map(sel => row.querySelector(sel));
      const original = fields.map(field => field.value);
      const button = row.querySelector(".save-student");
      const refresh = () => {
        const changed = fields.some((field, index) => field.value !== original[index]);
        row.classList.toggle("row-dirty", changed);
        button.classList.toggle("primary", changed);
        button.classList.toggle("secondary", !changed);
        button.textContent = changed ? "저장 필요" : "수정 저장";
      };
      fields.forEach(field => {
        field.addEventListener("input", refresh);
        field.addEventListener("change", refresh);
      });
    });

    document.querySelectorAll(".view-student-schedule").forEach(button => button.addEventListener("click", () => {
      const row = button.closest("tr");
      openStudentSchedule(row.dataset.studentId).catch(error => showToast(error.message || "시간표를 불러오지 못했습니다.", true));
    }));

    document.querySelectorAll(".save-student").forEach(button => button.addEventListener("click", async () => {
      const row = button.closest("tr");
      const id = row.dataset.studentId;
      const payload = {
        name: row.querySelector(".student-name").value.trim(),
        student_no: row.querySelector(".student-no").value.trim(),
        work_type: row.querySelector(".student-work-type").value,
        active: row.querySelector(".student-active").value === "true",
      };
      button.disabled = true;
      try {
        const response = await fetch(`/api/admin/students/${id}`, {
          method: "PUT",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify(payload),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail);
        showToast("학생 정보를 수정했습니다. 기존 자동배정 결과는 초기화되었습니다.");
        await loadStudents();
        await loadRun();
      } catch (error) {
        showToast(error.message || "학생 정보 수정에 실패했습니다.", true);
      } finally {
        button.disabled = false;
      }
    }));
  }

  const cloneSchedule = schedule => JSON.parse(JSON.stringify(schedule || {}));

  function renderStudentSchedulePopupTable() {
    const table = document.getElementById("studentSchedulePopupTable");
    if (!table || !currentAdminSchedule) return;
    table.classList.toggle("editing", adminScheduleEditing);
    table.innerHTML = `
      <thead><tr><th>시간</th>${cfg.days.map(day => `<th>${day}요일</th>`).join("")}</tr></thead>
      <tbody>${cfg.hours.map(hour => `
        <tr>
          <th>${String(hour).padStart(2,"0")}:00~${String(hour + 1).padStart(2,"0")}:00</th>
          ${cfg.days.map(day => {
            const value = currentAdminSchedule?.[day]?.[String(hour)] || "unselected";
            return `<td><div class="admin-student-schedule-cell ${escapeHtml(value)}" data-day="${escapeHtml(day)}" data-hour="${hour}" data-status="${escapeHtml(value)}" style="${statusStyle(value)}">${escapeHtml(statusLabel(value))}</div></td>`;
          }).join("")}
        </tr>`).join("")}
      </tbody>
      <tfoot><tr>
        <th>1순위 합계</th>
        ${cfg.days.map(day => `<td class="popup-day-total" data-day="${escapeHtml(day)}">0시간</td>`).join("")}
      </tr></tfoot>`;
    renderStudentSchedulePopupTotals();
  }

  // 팝업 시간표의 요일별 1순위 시간과 주간 1·2·3순위 합계. 관리자 수정 중에도 칸을 바꿀 때마다 다시 센다.
  function renderStudentSchedulePopupTotals() {
    if (!currentAdminSchedule) return;
    const weekly = {first: 0, second: 0, third: 0};
    cfg.days.forEach(day => {
      let firstHours = 0;
      cfg.hours.forEach(hour => {
        const value = currentAdminSchedule?.[day]?.[String(hour)];
        if (value in weekly) weekly[value] += 1;
        if (value === "first") firstHours += 1;
      });
      const cell = document.querySelector(`#studentSchedulePopupTable .popup-day-total[data-day="${CSS.escape(day)}"]`);
      if (cell) {
        cell.textContent = `${firstHours}시간`;
        cell.classList.toggle("zero", firstHours === 0);
      }
    });
    const box = document.getElementById("studentSchedulePopupTotals");
    if (box) box.innerHTML = `
      <span class="popup-total first">총 희망 근로시간(1순위) 주 <strong>${weekly.first}시간</strong></span>
      <span class="popup-total">2순위 <strong>${weekly.second}시간</strong></span>
      <span class="popup-total">3순위 <strong>${weekly.third}시간</strong></span>`;
  }

  function setAdminScheduleEditing(enabled) {
    adminScheduleEditing = enabled;
    const editor = document.getElementById("adminScheduleEditor");
    const saveActions = document.getElementById("adminScheduleSaveActions");
    const editButton = document.getElementById("adminEditScheduleButton");
    editor.hidden = !enabled;
    saveActions.hidden = !enabled;
    editButton.textContent = enabled ? "수정 중" : "관리자 수정";
    editButton.disabled = enabled || Boolean(latestStudentAccess?.is_open);
    renderStudentSchedulePopupTable();
  }

  async function openStudentSchedule(studentId) {
    const response = await fetch(`/api/admin/students/${studentId}/schedule`);
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "시간표를 불러오지 못했습니다.");
    currentScheduleStudentId = String(studentId);
    currentScheduleRecord = data;
    currentAdminSchedule = cloneSchedule(data.schedule);
    currentAdminScheduleBackup = null;
    adminScheduleEditing = false;
    renderStudentAccess(data.student_access || latestStudentAccess || {is_open:true, message:""});
    const state = data.state || "not_started";
    document.getElementById("studentScheduleModalTitle").textContent = `${data.student.name} 시간표`;
    const stateChip = document.getElementById("studentScheduleState");
    stateChip.className = `status-pill ${state}`;
    stateChip.textContent = stateLabel[state] || state;
    document.getElementById("studentScheduleMeta").innerHTML = `
      <span class="meta-chip">학번 ${escapeHtml(data.student.student_no)}</span>
      <span class="meta-chip">${escapeHtml(data.student.work_type || "유형 미지정")}${data.student.work_type ? "형" : ""}</span>
      <span class="meta-chip">${data.student.active ? "활성" : "비활성"}</span>
      <span class="meta-chip">마지막 저장 ${escapeHtml(fmt(data.saved_at))}</span>`;
    setAdminScheduleEditing(false);
    document.getElementById("studentScheduleModal").classList.add("open");
    document.getElementById("studentScheduleModal").setAttribute("aria-hidden", "false");
    document.body.style.overflow = "hidden";
  }

  function closeStudentSchedule() {
    if (adminScheduleEditing && currentAdminScheduleBackup) currentAdminSchedule = cloneSchedule(currentAdminScheduleBackup);
    setAdminScheduleEditing(false);
    document.getElementById("studentScheduleModal").classList.remove("open");
    document.getElementById("studentScheduleModal").setAttribute("aria-hidden", "true");
    document.body.style.overflow = "";
    currentScheduleStudentId = null;
    currentScheduleRecord = null;
    currentAdminSchedule = null;
    currentAdminScheduleBackup = null;
  }

  function startAdminScheduleEdit() {
    if (latestStudentAccess?.is_open) {
      showToast("학생 입력기간 중에는 관리자 수정이 잠겨 있습니다.", true);
      return;
    }
    currentAdminScheduleBackup = cloneSchedule(currentAdminSchedule);
    setAdminScheduleEditing(true);
  }

  function cancelAdminScheduleEdit() {
    if (currentAdminScheduleBackup) currentAdminSchedule = cloneSchedule(currentAdminScheduleBackup);
    currentAdminScheduleBackup = null;
    setAdminScheduleEditing(false);
    showToast("관리자 수정 내용을 취소했습니다.");
  }

  function maxConsecutiveAvailable(day, hour, status) {
    let current = 0, maximum = 0;
    cfg.hours.forEach(h => {
      const value = h === hour ? status : currentAdminSchedule?.[day]?.[String(h)];
      if (["first", "second", "third"].includes(value)) {
        current += 1;
        maximum = Math.max(maximum, current);
      } else current = 0;
    });
    return maximum;
  }

  function editAdminScheduleCell(cell) {
    if (!adminScheduleEditing || !cell || cell.dataset.status === "closed") return;
    const day = cell.dataset.day;
    const hour = Number(cell.dataset.hour);
    if (["first", "second", "third"].includes(adminScheduleBrush) && maxConsecutiveAvailable(day, hour, adminScheduleBrush) > 4) {
      showToast("최대 연속 근로는 4시간까지 가능합니다.", true);
      return;
    }
    currentAdminSchedule[day][String(hour)] = adminScheduleBrush;
    cell.dataset.status = adminScheduleBrush;
    cell.className = `admin-student-schedule-cell ${adminScheduleBrush}`;
    cell.setAttribute("style", statusStyle(adminScheduleBrush));
    cell.textContent = statusLabel(adminScheduleBrush);
    renderStudentSchedulePopupTotals();
  }

  async function saveAdminScheduleEdit() {
    if (!currentScheduleStudentId || !currentScheduleRecord) return;
    const state = currentScheduleRecord.state === "submitted" ? "submitted" : "draft";
    const response = await fetch(`/api/admin/students/${currentScheduleStudentId}/schedule`, {
      method: "PUT",
      headers: {"Content-Type":"application/json"},
      body: JSON.stringify({schedule: currentAdminSchedule, state}),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "관리자 수정사항을 저장하지 못했습니다.");
    currentScheduleRecord = {...currentScheduleRecord, ...data, state};
    currentAdminScheduleBackup = null;
    setAdminScheduleEditing(false);
    document.getElementById("studentScheduleMeta").innerHTML = `
      <span class="meta-chip">학번 ${escapeHtml(currentScheduleRecord.student.student_no)}</span>
      <span class="meta-chip">${escapeHtml(currentScheduleRecord.student.work_type || "유형 미지정")}${currentScheduleRecord.student.work_type ? "형" : ""}</span>
      <span class="meta-chip">${currentScheduleRecord.student.active ? "활성" : "비활성"}</span>
      <span class="meta-chip">마지막 저장 ${escapeHtml(fmt(data.saved_at))}</span>
      <span class="meta-chip">수정자 ${escapeHtml(data.edited_by || "관리자")}</span>`;
    showToast("관리자 수정사항을 저장했습니다. 기존 자동배정 결과는 초기화되었습니다.");
    await loadStudents();
    await loadRun();
  }

  const scheduleCell = people => {
    if (!people) return '<span class="closed-label">운영 안 함</span>';
    if (!people.length) return '<span class="muted">미배정</span>';
    return people.map(person => `<span class="person-chip type-${escapeHtml(person.work_type || "none")}">${escapeHtml(person.name)}</span>`).join("");
  };

  function renderScheduleTable(elementId, schedule) {
    const table = document.getElementById(elementId);
    if (!schedule || !Object.keys(schedule).length) {
      table.innerHTML = '<tbody><tr><td class="empty-result">아직 생성된 시간표가 없습니다.</td></tr></tbody>';
      return;
    }
    table.innerHTML = `
      <thead><tr><th>시간</th>${cfg.days.map(day => `<th>${day}요일</th>`).join("")}</tr></thead>
      <tbody>${cfg.hours.map(hour => `
        <tr><th>${String(hour).padStart(2,"0")}:00~${String(hour + 1).padStart(2,"0")}:00</th>
        ${cfg.days.map(day => `<td>${scheduleCell(schedule?.[day]?.[String(hour)])}</td>`).join("")}
        </tr>`).join("")}
      </tbody>`;
  }

  function restoreDeskSettings(summary) {
    const settings = summary?.desk_settings;
    if (!settings) return;
    document.getElementById("deskWeeklyMaxA").value = settings.weekly_max_a ?? "";
    document.getElementById("deskWeeklyMaxB").value = settings.weekly_max_b ?? "";
    document.getElementById("deskDailyMax").value = settings.daily_max ?? "";
    selectedTwoPersonSlots.clear();
    (settings.two_person_slots || []).forEach(key => selectedTwoPersonSlots.add(key));
    renderTwoPersonGrid();
  }

  function renderRun(run) {
    const download = document.getElementById("downloadScheduleButton");
    if (!run) {
      document.getElementById("scheduleMetrics").innerHTML = "";
      document.getElementById("scheduleWarnings").innerHTML = "";
      renderScheduleTable("fullScheduleTable", null);
      renderScheduleTable("deskScheduleTable", null);
      document.getElementById("studentAssignmentRows").innerHTML = '<tr><td colspan="6" class="empty-result">아직 생성된 배정 결과가 없습니다.</td></tr>';
      download.classList.add("disabled-link");
      return;
    }
    const summary = run.summary || {};
    const hasDesk = run.desk_schedule && Object.keys(run.desk_schedule).length > 0;
    download.classList.toggle("disabled-link", !hasDesk);
    if (summary.full_settings?.min_staff) document.getElementById("fullMinStaff").value = summary.full_settings.min_staff;
    restoreDeskSettings(summary);

    document.getElementById("scheduleMetrics").innerHTML = `
      <div class="metric"><span>학생 수</span><strong>${summary.student_count ?? 0}명</strong></div>
      <div class="metric"><span>전체 시간 인원</span><strong>${summary.full_min_staff ?? 0}~${summary.full_max_staff ?? 0}명</strong><small>최소 설정 ${summary.full_min_staff_setting ?? summary.full_settings?.min_staff ?? "-"}명 · 2·3순위 교체 ${summary.fallback_swap_count ?? 0}회</small></div>
      <div class="metric"><span>데스크 블록</span><strong>${summary.two_hour_blocks ?? 0}개</strong><small>1시간 ${summary.one_hour_blocks ?? 0}개 · 부족 ${summary.desk_shortage_count ?? 0}칸</small></div>`;

    const warnings = summary.warnings || [];
    document.getElementById("scheduleWarnings").innerHTML = warnings.length
      ? `<div class="alert warning"><strong>배정 참고사항</strong><ul>${warnings.slice(0, 14).map(item => `<li>${escapeHtml(item)}</li>`).join("")}</ul>${warnings.length > 14 ? `<p>외 ${warnings.length - 14}건은 Excel 생성정보 시트에서 확인할 수 있습니다.</p>` : ""}</div>`
      : '<div class="alert success">현재 설정 조건으로 시간표가 생성되었습니다.</div>';

    renderScheduleTable("fullScheduleTable", run.full_schedule);
    renderScheduleTable("deskScheduleTable", run.desk_schedule);
    document.getElementById("studentAssignmentRows").innerHTML = (run.student_summary || []).map(student => `
      <tr><td>${escapeHtml(student.name)}</td><td>${escapeHtml(student.student_no)}</td><td>${escapeHtml(student.work_type)}형</td><td>${student.target_hours ?? student.full_hours}시간</td><td>${student.full_hours}시간</td><td>${student.desk_hours}시간</td></tr>`).join("");
  }

  async function loadRun() {
    const response = await fetch("/api/admin/demo/latest");
    if (!response.ok) return;
    const {run} = await response.json();
    renderRun(run);
  }

  function renderTwoPersonGrid() {
    document.querySelectorAll(".desk-count-cell:not(.closed)").forEach(button => {
      const key = `${button.dataset.day}:${button.dataset.hour}`;
      const selected = selectedTwoPersonSlots.has(key);
      button.classList.toggle("selected", selected);
      button.textContent = selected ? "2명" : "3명";
    });
  }

  // 데스크 2인 칸 선택: 학생 시간표 입력처럼 누른 채 밀면(마우스·손가락 모두) 지나간 칸을 바꾼다.
  // 시작 칸이 3명이면 지나간 칸을 2명으로 선택하고, 2명이면 3명으로 해제한다.
  // 빨리 밀어 중간 칸의 이벤트를 건너뛰어도 직전 칸과 지금 칸 사이를 채워 빠지는 칸이 없게 한다.
  // 모드가 바뀌면 운영 칸이 달라지므로 누르는 시점에 closed 여부를 확인한다.
  const deskGrid = document.getElementById("deskTwoPersonGrid");
  let deskDrag = null;
  const deskCellAt = target => {
    const button = target?.closest?.(".desk-count-cell");
    return button && !button.classList.contains("closed") ? button : null;
  };
  const deskKey = button => `${button.dataset.day}:${button.dataset.hour}`;
  const deskPos = button => ({day: cfg.days.indexOf(button.dataset.day), hour: cfg.hours.indexOf(Number(button.dataset.hour))});
  const deskCellAtPos = (day, hour) => deskCellAt(deskGrid.querySelector(`.desk-count-cell[data-day="${CSS.escape(cfg.days[day])}"][data-hour="${cfg.hours[hour]}"]`));
  const setDeskSlot = (button, twoPerson) => {
    if (twoPerson) selectedTwoPersonSlots.add(deskKey(button));
    else selectedTwoPersonSlots.delete(deskKey(button));
  };
  const slideDeskTo = button => {
    const to = deskPos(button);
    const from = deskDrag.last;
    const steps = Math.max(Math.abs(to.day - from.day), Math.abs(to.hour - from.hour));
    for (let step = 1; step <= steps; step += 1) {
      const cell = deskCellAtPos(
        Math.round(from.day + (to.day - from.day) * step / steps),
        Math.round(from.hour + (to.hour - from.hour) * step / steps),
      );
      if (cell) setDeskSlot(cell, deskDrag.twoPerson);
    }
    deskDrag.last = to;
    renderTwoPersonGrid();
  };
  deskGrid.addEventListener("pointerdown", event => {
    if (event.button !== 0) return;
    const button = deskCellAt(event.target);
    if (!button) return;
    event.preventDefault();
    deskDrag = {pointerId: event.pointerId, twoPerson: !selectedTwoPersonSlots.has(deskKey(button)), last: deskPos(button)};
    try { deskGrid.setPointerCapture(event.pointerId); } catch (_) {}
    deskGrid.classList.add("dragging");
    setDeskSlot(button, deskDrag.twoPerson);
    renderTwoPersonGrid();
  });
  deskGrid.addEventListener("pointermove", event => {
    if (!deskDrag || event.pointerId !== deskDrag.pointerId) return;
    event.preventDefault();
    const button = deskCellAt(document.elementFromPoint(event.clientX, event.clientY));
    if (button) slideDeskTo(button);
  });
  const endDeskDrag = () => {
    if (!deskDrag) return;
    try { deskGrid.releasePointerCapture(deskDrag.pointerId); } catch (_) {}
    deskDrag = null;
    deskGrid.classList.remove("dragging");
  };
  deskGrid.addEventListener("pointerup", endDeskDrag);
  deskGrid.addEventListener("pointercancel", endDeskDrag);
  window.addEventListener("pointerup", endDeskDrag);
  // 마우스·손가락은 pointerdown에서 이미 바꿨으므로, click은 키보드(Enter·Space, detail 0)만 처리한다.
  deskGrid.addEventListener("click", event => {
    if (event.detail !== 0) return;
    const button = deskCellAt(event.target);
    if (!button) return;
    setDeskSlot(button, !selectedTwoPersonSlots.has(deskKey(button)));
    renderTwoPersonGrid();
  });

  document.getElementById("termModeSegment").addEventListener("click", event => {
    const button = event.target.closest("button[data-mode]");
    if (!button || button.disabled) return;
    pendingTermMode = button.dataset.mode;
    renderTermModeSegment();
  });
  document.getElementById("clearTwoPersonSlots").addEventListener("click", () => {
    selectedTwoPersonSlots.clear();
    renderTwoPersonGrid();
  });

  document.getElementById("accessModeSegment").addEventListener("click", event => {
    const button = event.target.closest("button[data-access-mode]");
    if (!button) return;
    pendingAccessMode = button.dataset.accessMode;
    renderAccessForm();
  });
  ["studentAccessStart", "studentAccessEnd"].forEach(id => {
    document.getElementById(id).addEventListener("input", renderTermModeSegment);
  });

  document.getElementById("saveAccessButton").addEventListener("click", async event => {
    if (!accessFormDirty()) { showToast("바뀐 내용이 없습니다."); return; }
    const accessMode = pendingAccessMode;
    const startAt = document.getElementById("studentAccessStart").value;
    const endAt = document.getElementById("studentAccessEnd").value;
    if (accessMode === "window" && (!startAt || !endAt)) { showToast("기간 지정은 입력 시작과 마감 시간을 모두 선택해 주세요.", true); return; }
    const button = event.currentTarget;
    const nextMode = pendingTermMode;
    const modeChanging = nextMode !== currentTermMode;
    const locking = accessMode === "locked" && latestStudentAccess?.access_mode !== "locked";
    button.disabled = true;
    try {
      if (modeChanging) {
        // 확인창의 초기화 건수와 열림 여부는 저장 직전 서버 상태로 판단한다.
        const statusResponse = await fetch("/api/admin/student-access");
        const status = await statusResponse.json();
        if (!statusResponse.ok) throw new Error(status.detail);
        renderStudentAccess(status);
        pendingAccessMode = accessMode;
        if (status.is_open && pendingAccessWouldBeOpen()) {
          renderAccessForm();
          showToast("학생 입력이 열려 있는 동안에는 근로 모드를 바꿀 수 없습니다. 입력 상태를 '잠금'으로 함께 선택해 주세요.", true);
          return;
        }
        const message = `${locking ? "학생 입력을 잠그고 " : ""}${termModeLabel(currentTermMode)} → ${termModeWithParticle(nextMode)} 바뀝니다.\n`
          + `저장된 스케줄 ${status.schedule_count ?? 0}건(임시저장·비활성 학생 포함)이 초기화됩니다(학생 명단·변경 이력은 유지).\n계속할까요?`;
        if (!confirm(message)) return;
      } else if (locking && !confirm("학생 입력을 잠글까요? 이미 로그인한 학생도 다음 요청부터 더 이상 수정할 수 없습니다.")) {
        return;
      }
      const response = await fetch("/api/admin/student-access", {
        method:"PUT", headers:{"Content-Type":"application/json"},
        body:JSON.stringify({access_mode:accessMode, start_at:startAt, end_at:endAt, term_mode:nextMode, confirm_mode_change:modeChanging})
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail);
      if (data.mode_changed) applyTermMode(data.term_mode);
      renderStudentAccess(data);
      const accessText = `${data.access_mode_label}(${data.is_open ? "학생 로그인 가능" : "학생 로그인 잠금"})`;
      if (data.mode_changed) {
        showToast(`입력 상태를 ${accessText}으로 저장하고, 근로 모드를 ${termModeWithParticle(data.term_mode)} 바꿔 스케줄 ${data.cleared_schedule_count}건을 초기화했습니다.`);
        await loadStudents();
        await loadRun();
        await loadResetStatus();
      } else {
        showToast(`입력 상태를 ${accessText}으로 저장했습니다.`);
      }
    } catch (error) { showToast(error.message || "저장에 실패했습니다.", true); }
    finally { button.disabled = false; }
  });

  // --- 데이터 백업 및 초기화(docs/spec.md 5.8) ---------------------------
  let latestResetStatus = null;
  let resetCountdownTimer = null;
  const formatSeoulTime = iso => iso
    ? new Date(iso).toLocaleString("ko-KR", {timeZone:"Asia/Seoul", year:"numeric", month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", second:"2-digit", hour12:false})
    : "";

  function backupSecondsLeft() {
    if (!latestResetStatus?.backup_valid_until) return 0;
    return Math.max(0, Math.floor((new Date(latestResetStatus.backup_valid_until).getTime() - Date.now()) / 1000));
  }

  function renderResetZone() {
    const status = latestResetStatus;
    const box = document.getElementById("resetStatus");
    if (!status || !box) return;
    const counts = status.counts || {};
    const backupLine = status.last_backup_at
      ? `${formatSeoulTime(status.last_backup_at)} · ${escapeHtml(status.last_backup_by || "")}`
      : "없음";
    const resetLine = status.last_reset_at
      ? `${formatSeoulTime(status.last_reset_at)} · ${escapeHtml(status.last_reset_kind_label || "")} · ${escapeHtml(status.last_reset_by || "")}`
      : "없음";
    box.innerHTML = `<div><strong>현재 데이터</strong> · 학생 ${counts.students ?? 0}명 · 스케줄 ${counts.schedules ?? 0}건 · 변경 이력 ${(counts.schedule_revisions ?? 0) + (counts.schedule_audits ?? 0)}건 · 배정 결과 ${counts.schedule_runs ?? 0}건</div>`
      + `<div><strong>마지막 백업</strong> · ${backupLine}</div>`
      + `<div><strong>마지막 초기화</strong> · ${resetLine}</div>`;
    document.getElementById("resetBackupMinutes").textContent = status.backup_valid_minutes ?? 10;

    const accessOpen = Boolean(latestStudentAccess ? latestStudentAccess.is_open : status.student_access_open);
    document.getElementById("resetAccessNotice").hidden = !accessOpen;

    const secondsLeft = backupSecondsLeft();
    const backupValid = secondsLeft > 0;
    const backupState = document.getElementById("resetBackupState");
    const allState = document.getElementById("resetAllState");
    if (backupValid) {
      const remain = `${Math.floor(secondsLeft / 60)}분 ${String(secondsLeft % 60).padStart(2, "0")}초`;
      backupState.className = "reset-note ok";
      backupState.textContent = `백업 유효 · 전체 초기화 가능 시간 ${remain} 남음`;
      allState.className = "reset-note ok";
      allState.textContent = `백업 확인됨 · ${remain} 안에 실행하세요.`;
    } else {
      backupState.className = "reset-note";
      backupState.textContent = status.last_backup_at ? "백업 유효 시간이 지났습니다. 전체 초기화 전에 다시 받으세요." : "";
      allState.className = "reset-note warn";
      allState.textContent = "먼저 백업 파일을 받아야 실행할 수 있습니다.";
    }
    const texts = status.confirm_texts || {};
    document.getElementById("resetSchedulesButton").disabled = accessOpen
      || document.getElementById("resetSchedulesConfirm").value.trim() !== texts.schedules;
    document.getElementById("resetAllButton").disabled = accessOpen || !backupValid
      || document.getElementById("resetAllConfirm").value.trim() !== texts.all;

    // 백업이 유효한 동안만 1초마다 남은 시간을 다시 그린다.
    if (backupValid && !resetCountdownTimer) {
      resetCountdownTimer = setInterval(() => {
        if (backupSecondsLeft() <= 0) { clearInterval(resetCountdownTimer); resetCountdownTimer = null; }
        renderResetZone();
      }, 1000);
    }
  }

  async function loadResetStatus() {
    const response = await fetch("/api/admin/reset/status");
    if (!response.ok) return;
    latestResetStatus = await response.json();
    renderResetZone();
  }

  // 펼칠 때마다 최신 건수·백업 상태를 다시 불러온다(다른 탭에서 바뀌었을 수 있음).
  document.getElementById("dangerZone").addEventListener("toggle", event => {
    if (event.currentTarget.open) loadResetStatus();
  });
  ["resetSchedulesConfirm", "resetAllConfirm"].forEach(id => {
    document.getElementById(id).addEventListener("input", renderResetZone);
  });

  document.getElementById("resetBackupButton").addEventListener("click", async event => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const response = await fetch("/api/admin/reset/backup", {method:"POST"});
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.detail || "백업 파일을 만들지 못했습니다.");
      }
      const blob = await response.blob();
      const disposition = response.headers.get("Content-Disposition") || "";
      const filename = (disposition.match(/filename="([^"]+)"/) || [])[1] || "lissurary-backup.json";
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url; link.download = filename;
      document.body.appendChild(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      showToast(`백업 파일(${filename})을 받았습니다.`);
      await loadResetStatus();
    } catch (error) { showToast(error.message, true); }
    finally { button.disabled = false; }
  });

  async function runReset(kind) {
    const isAll = kind === "all";
    const input = document.getElementById(isAll ? "resetAllConfirm" : "resetSchedulesConfirm");
    const button = document.getElementById(isAll ? "resetAllButton" : "resetSchedulesButton");
    const counts = latestResetStatus?.counts || {};
    const message = isAll
      ? `학생 ${counts.students ?? 0}명과 스케줄·변경 이력·배정 결과를 모두 지웁니다. 되돌릴 수 없습니다.\n계속할까요?`
      : `저장된 스케줄 ${counts.schedules ?? 0}건과 배정 결과를 지웁니다(학생 명단·변경 이력은 유지). 되돌릴 수 없습니다.\n계속할까요?`;
    if (!confirm(message)) return;
    button.disabled = true;
    try {
      const response = await fetch(`/api/admin/reset/${isAll ? "all" : "schedules"}`, {
        method:"POST", headers:{"Content-Type":"application/json"},
        body:JSON.stringify({confirm_text:input.value.trim()})
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "초기화에 실패했습니다.");
      input.value = "";
      latestResetStatus = data.status;
      renderResetZone();
      showToast(isAll ? "학생 명단과 스케줄을 모두 초기화했습니다." : "스케줄을 초기화했습니다. 학생 명단은 그대로입니다.");
      await loadStudents();
      await loadRun();
    } catch (error) {
      showToast(error.message, true);
      await loadResetStatus();
    }
  }
  document.getElementById("resetSchedulesButton").addEventListener("click", () => runReset("schedules"));
  document.getElementById("resetAllButton").addEventListener("click", () => runReset("all"));

  document.getElementById("adminEditScheduleButton").addEventListener("click", startAdminScheduleEdit);
  document.getElementById("cancelAdminScheduleEdit").addEventListener("click", cancelAdminScheduleEdit);
  document.getElementById("saveAdminScheduleEdit").addEventListener("click", () => saveAdminScheduleEdit().catch(error => showToast(error.message, true)));
  document.getElementById("closeStudentScheduleModal").addEventListener("click", closeStudentSchedule);
  document.getElementById("studentScheduleModal").addEventListener("click", event => { if (event.target.id === "studentScheduleModal") closeStudentSchedule(); });
  document.getElementById("studentSchedulePopupTable").addEventListener("click", event => editAdminScheduleCell(event.target.closest(".admin-student-schedule-cell")));
  document.querySelectorAll(".admin-schedule-brush").forEach(button => button.addEventListener("click", () => {
    adminScheduleBrush = button.dataset.status;
    document.querySelectorAll(".admin-schedule-brush").forEach(item => item.classList.toggle("active", item === button));
  }));
  document.addEventListener("keydown", event => { if (event.key === "Escape" && document.getElementById("studentScheduleModal").classList.contains("open")) closeStudentSchedule(); });

  document.querySelectorAll(".admin-tab").forEach(button => button.addEventListener("click", () => {
    document.querySelectorAll(".admin-tab").forEach(item => item.classList.toggle("active", item === button));
    document.querySelectorAll(".admin-tab-panel").forEach(panel => panel.classList.toggle("active", panel.id === `tab-${button.dataset.tab}`));
  }));

  document.getElementById("addStudentForm").addEventListener("submit", async event => {
    event.preventDefault();
    const form = new FormData(event.target);
    const payload = {
      name: String(form.get("name") || "").trim(),
      student_no: String(form.get("student_no") || "").trim(),
      work_type: String(form.get("work_type") || ""),
      active: true,
    };
    try {
      const response = await fetch("/api/admin/students", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(payload),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail);
      event.target.reset();
      showToast("학생을 등록했습니다. 이제 해당 이름과 학번으로 로그인할 수 있습니다.");
      await loadStudents();
      await loadRun();
    } catch (error) {
      showToast(error.message || "학생 등록에 실패했습니다.", true);
    }
  });

  document.getElementById("importForm").addEventListener("submit", async event => {
    event.preventDefault();
    const formData = new FormData(event.target);
    const mode = formData.get("mode");
    if (mode === "sync" && !confirm("전체 명단 동기화를 하면 CSV에 없는 기존 학생은 비활성화됩니다. 계속할까요?")) return;
    const response = await fetch("/api/admin/import-users", {method:"POST", body:formData});
    const data = await response.json();
    if (response.ok) {
      showToast(mode === "sync" ? `${data.count}명 기준으로 전체 명단을 동기화했습니다.` : `${data.count}명의 학생을 추가/수정했습니다.`);
      await loadStudents();
      await loadRun();
    } else showToast(data.detail, true);
  });

  // 테스트용 도구는 ENABLE_TEST_TOOLS가 켜진 환경에서만 화면에 있다.
  document.getElementById("generateDummyButton")?.addEventListener("click", async event => {
    if (!confirm("현재 활성 명단을 테스트용 더미학생 40명으로 교체하고 가상 제출 데이터를 생성할까요? 실사용 중에는 사용하지 마세요.")) return;
    const button = event.currentTarget;
    button.disabled = true;
    button.textContent = "생성 중...";
    try {
      const response = await fetch("/api/admin/demo/generate-students", {method:"POST"});
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail);
      showToast(`${data.count}명의 테스트용 더미데이터를 생성했습니다.`);
      await loadStudents();
      renderRun(null);
    } catch (error) {
      showToast(error.message || "더미데이터 생성에 실패했습니다.", true);
    } finally {
      button.disabled = false;
      button.textContent = "40명 더미데이터 생성";
    }
  });

  document.getElementById("generateFullButton").addEventListener("click", async event => {
    const minStaff = Number(document.getElementById("fullMinStaff").value);
    if (generationLocked()) { showToast("학생 입력을 잠금으로 저장한 뒤 작성할 수 있습니다.", true); return; }
    if (!Number.isInteger(minStaff) || minStaff < 1) { showToast("시간당 최소 인원을 입력해 주세요.", true); return; }
    if (latestReadiness && !latestReadiness.ready) {
      showToast(latestReadiness.active_count === 0 ? "먼저 학생 명단을 등록해 주세요." : "활성 학생 전원이 최종 제출한 뒤 생성할 수 있습니다.", true);
      return;
    }
    const button = event.currentTarget;
    button.disabled = true;
    button.dataset.busy = "1";
    button.textContent = "전체 시간표 계산 중...";
    try {
      const response = await fetch("/api/admin/demo/generate-full", {
        method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({min_staff:minStaff})
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail);
      renderRun(data.run);
      showToast("전체 시간표를 생성했습니다. 2·3순위 교체가 필요한 경우 자동 반영됩니다.");
    } catch (error) {
      showToast(error.message || "전체 시간표 생성에 실패했습니다.", true);
    } finally {
      delete button.dataset.busy;
      button.disabled = generationLocked();
      button.textContent = "전체 시간표 작성";
    }
  });

  document.getElementById("generateDeskButton").addEventListener("click", async event => {
    if (generationLocked()) { showToast("학생 입력을 잠금으로 저장한 뒤 작성할 수 있습니다.", true); return; }
    const weeklyA = Number(document.getElementById("deskWeeklyMaxA").value);
    const weeklyB = Number(document.getElementById("deskWeeklyMaxB").value);
    const dailyMax = Number(document.getElementById("deskDailyMax").value);
    if (![weeklyA, weeklyB, dailyMax].every(value => Number.isInteger(value) && value >= 1)) {
      showToast("A형·B형 주 최대 데스크 시간과 하루 최대 데스크 시간을 모두 입력해 주세요.", true);
      return;
    }
    const button = event.currentTarget;
    button.disabled = true;
    button.dataset.busy = "1";
    button.textContent = "데스크 배정 계산 중...";
    try {
      const response = await fetch("/api/admin/demo/generate-desk", {
        method:"POST",
        headers:{"Content-Type":"application/json"},
        body:JSON.stringify({
          weekly_max_a:weeklyA,
          weekly_max_b:weeklyB,
          daily_max:dailyMax,
          two_person_slots:[...selectedTwoPersonSlots]
        })
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail);
      renderRun(data.run);
      showToast("데스크 시간표를 생성했습니다.");
    } catch (error) {
      showToast(error.message || "데스크 시간표 생성에 실패했습니다.", true);
    } finally {
      delete button.dataset.busy;
      button.disabled = generationLocked();
      button.textContent = "데스크 시간표 작성";
    }
  });

  renderTwoPersonGrid();
  loadStudentAccess();
  loadResetStatus();
  loadStudents();
  loadRun();
})();
