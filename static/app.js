/* ============================================================================
 * Oposiciones C1.2003 Informática — Offline-First + Bidirectional Sync Client
 * Works identically on:
 *   1) PC Desktop App (http://127.0.0.1:5050)
 *   2) Mobile PWA / Browser connected via QR (http://<PC_LAN_IP>:5050/?sync=1)
 *   3) Standalone Downloaded Offline App (Oposiciones_C1_Informatica_Movil.html)
 * ============================================================================ */

const TEST_MODES = {
    corto: { label: 'Test Corto', default_questions: 15, default_minutes: 15, default_penalty: false },
    similar: { label: 'Test Similar', default_questions: 50, default_minutes: 60, default_penalty: true },
    simulacro: { label: 'Simulacro Oficial C1.2003', default_questions: 100, default_minutes: 120, default_penalty: true },
    personalizado: { label: 'Test Personalizado', default_questions: 25, default_minutes: null, default_penalty: true },
};

const IDB_NAME = 'c1_oposiciones_offline_v1';
const IDB_STORE = 'kv';

const state = {
    isAndroidApk: Boolean(window.__BOOTSTRAP_OFFLINE__?.is_android_apk),
    isStandaloneFile: Boolean(window.__BOOTSTRAP_OFFLINE__) || window.location.protocol === 'file:',
    isMobileDevice: /Android|iPhone|iPad|iPod/i.test(navigator.userAgent || ''),
    pcUrl: '',
    onlineToPc: false,
    lastSyncedAt: null,
    bank: { exams: [], questions: [] },
    sessions: [], // Completed sessions (with client_uuid and answers[])
    deletedUuids: [], // Tombstones for bidirectional deletion sync
    activeTest: null,
    currentIdx: 0,
    answers: {},
    flagged: new Set(),
    elapsedSeconds: 0,
    timerHandle: null,
    reviewData: null,
    reviewFilter: 'all',
    bankPage: 1,
    bankTotalPages: 1,
    bankItems: [],
    bankDebounce: null,
    deferredInstallPrompt: null,
};

/* ------------------------- Storage (IndexedDB + fallback) ------------------------- */
function openIdb() {
    return new Promise((resolve, reject) => {
        if (!window.indexedDB) {
            resolve(null);
            return;
        }
        const req = indexedDB.open(IDB_NAME, 1);
        req.onupgradeneeded = () => {
            const db = req.result;
            if (!db.objectStoreNames.contains(IDB_STORE)) {
                db.createObjectStore(IDB_STORE);
            }
        };
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error);
    });
}

async function idbGet(key) {
    try {
        const db = await openIdb();
        if (!db) {
            const raw = localStorage.getItem(`c1_${key}`);
            return raw ? JSON.parse(raw) : null;
        }
        return await new Promise((resolve, reject) => {
            const tx = db.transaction(IDB_STORE, 'readonly');
            const req = tx.objectStore(IDB_STORE).get(key);
            req.onsuccess = () => resolve(req.result ?? null);
            req.onerror = () => reject(req.error);
        });
    } catch {
        try {
            const raw = localStorage.getItem(`c1_${key}`);
            return raw ? JSON.parse(raw) : null;
        } catch {
            return null;
        }
    }
}

async function idbSet(key, value) {
    try {
        const db = await openIdb();
        if (!db) {
            localStorage.setItem(`c1_${key}`, JSON.stringify(value));
            return;
        }
        await new Promise((resolve, reject) => {
            const tx = db.transaction(IDB_STORE, 'readwrite');
            tx.objectStore(IDB_STORE).put(value, key);
            tx.oncomplete = () => resolve();
            tx.onerror = () => reject(tx.error);
        });
    } catch {
        try {
            localStorage.setItem(`c1_${key}`, JSON.stringify(value));
        } catch {
            // ignore quota errors
        }
    }
}

async function persistLocalState() {
    await Promise.all([
        idbSet('pcUrl', state.pcUrl),
        idbSet('lastSyncedAt', state.lastSyncedAt),
        idbSet('bank', state.bank),
        idbSet('sessions', state.sessions),
        idbSet('deletedUuids', state.deletedUuids),
    ]);
}

async function loadLocalState() {
    const [pcUrl, lastSyncedAt, bank, sessions, deletedUuids] = await Promise.all([
        idbGet('pcUrl'),
        idbGet('lastSyncedAt'),
        idbGet('bank'),
        idbGet('sessions'),
        idbGet('deletedUuids'),
    ]);

    if (pcUrl) state.pcUrl = pcUrl;
    if (lastSyncedAt) state.lastSyncedAt = lastSyncedAt;
    if (bank && Array.isArray(bank.questions) && bank.questions.length > 0) state.bank = bank;
    if (Array.isArray(sessions)) state.sessions = sessions;
    if (Array.isArray(deletedUuids)) state.deletedUuids = deletedUuids;

    // Determine PC server URL
    if (!state.isStandaloneFile && window.location.origin.startsWith('http')) {
        state.pcUrl = window.location.origin;
    } else if (window.__BOOTSTRAP_OFFLINE__) {
        const boot = window.__BOOTSTRAP_OFFLINE__;
        if (!state.pcUrl && boot.pc_url) state.pcUrl = boot.pc_url;
        if ((!state.bank.questions || state.bank.questions.length === 0) && boot.bank) {
            state.bank = boot.bank;
        }
        // Merge embedded PC sessions without overwriting existing local tests
        mergeSessionsLocally(boot.sessions || [], boot.deleted_uuids || []);
        await persistLocalState();
    }
}

function mergeSessionsLocally(incomingSessions, incomingDeletedUuids) {
    const delSet = new Set([...state.deletedUuids, ...(incomingDeletedUuids || [])]);
    const byUuid = new Map();

    for (const s of state.sessions) {
        if (s.client_uuid && !delSet.has(s.client_uuid)) {
            byUuid.set(s.client_uuid, s);
        }
    }
    for (const s of incomingSessions || []) {
        if (s.client_uuid && !delSet.has(s.client_uuid)) {
            byUuid.set(s.client_uuid, { ...s, synced: true });
        }
    }

    state.deletedUuids = Array.from(delSet);
    state.sessions = Array.from(byUuid.values()).sort((a, b) =>
        String(b.finished_at || '').localeCompare(String(a.finished_at || ''))
    );
}

/* ------------------------- Helpers ------------------------- */
function generateUuid() {
    if (window.crypto && typeof window.crypto.randomUUID === 'function') {
        return window.crypto.randomUUID();
    }
    return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
        const r = (Math.random() * 16) | 0;
        return (c === 'x' ? r : (r & 0x3) | 0x8).toString(16);
    });
}

function normalizeStr(s) {
    return String(s || '')
        .normalize('NFKD')
        .replace(/[\u0300-\u036f]/g, '')
        .toLowerCase();
}

function escapeHtml(str) {
    return String(str ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
}

function formatTime(totalSec) {
    const s = Math.max(0, Math.floor(totalSec));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const sec = s % 60;
    const pad = (n) => String(n).padStart(2, '0');
    return h > 0 ? `${h}:${pad(m)}:${pad(sec)}` : `${pad(m)}:${pad(sec)}`;
}

function formatIsoDate(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString('es-ES', { dateStyle: 'short', timeStyle: 'short' });
}

function showToast(msg) {
    const el = document.getElementById('toast');
    el.textContent = msg;
    el.classList.remove('hidden');
    clearTimeout(el._timer);
    el._timer = setTimeout(() => el.classList.add('hidden'), 4200);
}

function apiUrl(path) {
    const base = (state.pcUrl || '').replace(/\/+$/, '');
    return base ? `${base}${path}` : path;
}

function getDeviceOrigin() {
    return state.isMobileDevice || state.isStandaloneFile ? 'mobile' : 'pc';
}

/* ------------------------- Bidirectional Sync ------------------------- */
function updateConnectionIndicators() {
    const statusEl = document.getElementById('connectionStatusText');
    const syncBtn = document.getElementById('syncBtn');
    const pendingCount = state.sessions.filter((s) => !s.synced).length;

    if (state.onlineToPc) {
        statusEl.textContent = state.lastSyncedAt
            ? `🟢 Conectado al PC · Sincronizado (${formatIsoDate(state.lastSyncedAt)})`
            : '🟢 Conectado al PC · Exámenes oficiales IAAP';
    } else {
        statusEl.textContent = '🟠 Modo Offline · Datos guardados en este dispositivo';
    }

    if (pendingCount > 0) {
        syncBtn.textContent = `🔄 Sincronizar (${pendingCount})`;
        syncBtn.classList.add('has-pending');
    } else {
        syncBtn.textContent = '🔄 Sincronizar';
        syncBtn.classList.remove('has-pending');
    }
}

async function syncWithPc({ silent = false, includeBank = false } = {}) {
    if (!state.pcUrl) {
        state.onlineToPc = false;
        updateConnectionIndicators();
        if (!silent) showToast('Configura la dirección del PC en "📱 Móvil / QR" para sincronizar.');
        return false;
    }

    const needBank = includeBank || !state.bank.questions || state.bank.questions.length === 0;
    const syncBtn = document.getElementById('syncBtn');
    if (!silent) syncBtn.textContent = '🔄 Sincronizando...';

    try {
        const controller = new AbortController();
        const timeoutId = setTimeout(() => controller.abort(), 7000);
        const res = await fetch(apiUrl('/api/sync'), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                sessions: state.sessions,
                deleted_uuids: state.deletedUuids,
                include_bank: needBank,
            }),
            signal: controller.signal,
        });
        clearTimeout(timeoutId);

        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();

        state.onlineToPc = true;
        state.lastSyncedAt = data.synced_at || new Date().toISOString();
        if (data.bank && Array.isArray(data.bank.questions) && data.bank.questions.length > 0) {
            state.bank = data.bank;
        }
        // Replace with authoritative merged list from PC (all marked synced)
        state.sessions = (data.sessions || []).map((s) => ({ ...s, synced: true }));
        state.deletedUuids = data.deleted_uuids || [];

        await persistLocalState();
        renderAllViews();
        updateConnectionIndicators();

        if (!silent) {
            const pushed = data.pushed_to_pc || 0;
            const pulled = data.pulled_from_pc || 0;
            if (pushed === 0 && pulled === 0) {
                showToast(`✅ Todo al día (${state.sessions.length} tests sincronizados).`);
            } else {
                showToast(`✅ Sincronizado: +${pushed} enviado(s) al PC, +${pulled} traído(s) del PC.`);
            }
        }
        return true;
    } catch {
        state.onlineToPc = false;
        updateConnectionIndicators();
        if (!silent) {
            showToast('🟠 No se detecta el PC en la red. Tus datos siguen seguros en modo Offline.');
        }
        return false;
    }
}

async function triggerManualSync() {
    await syncWithPc({ silent: false, includeBank: false });
}

/* ------------------------- Computed Stats & Rendering ------------------------- */
function computeOverview() {
    const exams = state.bank.exams || [];
    const questions = state.bank.questions || [];
    const sessions = state.sessions || [];

    let totalAnswered = 0;
    let totalCorrect = 0;
    let totalWrong = 0;
    let totalBlank = 0;
    let sumScore = 0;
    let bestScore = 0;

    for (const s of sessions) {
        totalAnswered += Number(s.answered_count || 0);
        totalCorrect += Number(s.correct_count || 0);
        totalWrong += Number(s.wrong_count || 0);
        totalBlank += Number(s.blank_count || 0);
        const sc = Number(s.score_over_10 || 0);
        sumScore += sc;
        if (sc > bestScore) bestScore = sc;
    }

    const avgScore = sessions.length > 0 ? sumScore / sessions.length : 0;
    const accuracy = totalAnswered > 0 ? Math.round((totalCorrect / totalAnswered) * 1000) / 10 : 0;

    return {
        total_exams: exams.length,
        total_questions: questions.length,
        total_sessions: sessions.length,
        avg_score_10: avgScore,
        best_score_10: bestScore,
        total_answered: totalAnswered,
        total_correct: totalCorrect,
        total_wrong: totalWrong,
        total_blank: totalBlank,
        accuracy_percent: accuracy,
    };
}

function renderAllViews() {
    const ov = computeOverview();
    document.getElementById('kpiQuestions').textContent = ov.total_questions;
    document.getElementById('kpiExams').textContent = `${ov.total_exams} exámenes oficiales IAAP`;
    document.getElementById('kpiSessions').textContent = ov.total_sessions;
    document.getElementById('kpiAnswered').textContent = `${ov.total_answered} preguntas respondidas`;
    document.getElementById('kpiAvg').textContent = `${ov.avg_score_10.toFixed(2)} / 10`;
    document.getElementById('kpiBest').textContent = `Mejor nota: ${ov.best_score_10.toFixed(2)} / 10`;
    document.getElementById('kpiAccuracy').textContent = `${ov.accuracy_percent}%`;
    document.getElementById('kpiRatio').textContent = `${ov.total_correct} aciertos · ${ov.total_wrong} fallos`;

    const exams = state.bank.exams || [];
    const boxWrap = document.getElementById('examCheckboxes');
    if (boxWrap.children.length === 0 && exams.length > 0) {
        boxWrap.innerHTML = exams.map((ex) => `
            <label class="exam-check">
                <input type="checkbox" class="exam-cb" value="${escapeHtml(ex.code)}" data-count="${ex.question_count}" checked onchange="updatePoolInfo()">
                <div>
                    <strong>${escapeHtml(ex.title)}</strong>
                    <span>${ex.question_count} preguntas (${escapeHtml(ex.turn)})</span>
                </div>
            </label>
        `).join('');
    }
    updatePoolInfo();

    const bankSel = document.getElementById('bankExamFilter');
    const prevSel = bankSel.value;
    bankSel.innerHTML = `<option value="">Todas las convocatorias (${ov.total_questions} preguntas)</option>` +
        exams.map((ex) => `<option value="${escapeHtml(ex.code)}">${escapeHtml(ex.title)} (${ex.question_count})</option>`).join('');
    if (prevSel) bankSel.value = prevSel;

    if (document.getElementById('tab-history').classList.contains('active')) {
        renderHistoryView();
    }
    if (document.getElementById('tab-bank').classList.contains('active')) {
        loadBankPage(state.bankPage || 1);
    }
}

/* ------------------------- Tabs & Setup ------------------------- */
function switchTab(tabId) {
    document.querySelectorAll('.tab-btn[data-tab]').forEach((btn) => {
        btn.classList.toggle('active', btn.dataset.tab === tabId);
    });
    document.querySelectorAll('.tab-panel').forEach((panel) => {
        panel.classList.toggle('active', panel.id === `tab-${tabId}`);
    });
    if (tabId === 'history') renderHistoryView();
    if (tabId === 'bank') loadBankPage(1);
}

document.querySelectorAll('.tab-btn[data-tab]').forEach((btn) => {
    btn.addEventListener('click', () => switchTab(btn.dataset.tab));
});

function toggleAllExams(checked) {
    document.querySelectorAll('.exam-cb').forEach((cb) => { cb.checked = checked; });
    updatePoolInfo();
}

function updatePoolInfo() {
    const selected = Array.from(document.querySelectorAll('.exam-cb:checked'));
    const total = selected.reduce((acc, el) => acc + Number(el.dataset.count || 0), 0);
    document.getElementById('selectedPoolInfo').textContent =
        `Banco disponible con tu selección: ${total} preguntas (${selected.length} exámenes)`;
}

/* ------------------------- Test Generation (Works Online & Offline) ------------------------- */
function shuffleArray(arr) {
    const copy = [...arr];
    for (let i = copy.length - 1; i > 0; i--) {
        const j = Math.floor(Math.random() * (i + 1));
        [copy[i], copy[j]] = [copy[j], copy[i]];
    }
    return copy;
}

function buildLocalTest(payload) {
    const mode = payload.mode || 'corto';
    const cfg = TEST_MODES[mode] || TEST_MODES.personalizado;
    const count = Math.max(1, Math.min(Number(payload.count || cfg.default_questions), 200));
    const penaltyEnabled = payload.penalty_enabled === undefined || payload.penalty_enabled === null
        ? cfg.default_penalty
        : Boolean(payload.penalty_enabled);
    const timeLimit = payload.time_limit_minutes === undefined && mode !== 'personalizado'
        ? cfg.default_minutes
        : (payload.time_limit_minutes || null);
    const includeReserve = payload.include_reserve !== false;
    const prioritizeFailed = Boolean(payload.prioritize_failed);
    const onlyIds = Array.isArray(payload.only_question_ids) ? new Set(payload.only_question_ids.map(Number)) : null;
    const examCodes = Array.isArray(payload.exam_codes) && payload.exam_codes.length > 0 ? new Set(payload.exam_codes) : null;

    let pool = (state.bank.questions || []).filter((q) => {
        if (onlyIds) return onlyIds.has(Number(q.id));
        if (examCodes && !examCodes.has(q.exam_code)) return false;
        if (!includeReserve && q.section === 'Reserva') return false;
        return true;
    });

    if (pool.length === 0) return null;

    let selected;
    if (onlyIds) {
        selected = shuffleArray(pool).slice(0, count);
    } else if (prioritizeFailed) {
        const failedSet = new Set();
        const seenSet = new Set();
        for (const s of state.sessions) {
            for (const a of (s.answers || [])) {
                seenSet.add(Number(a.question_id));
                if (a.selected_option && !a.is_correct) failedSet.add(Number(a.question_id));
            }
        }
        const t1 = shuffleArray(pool.filter((q) => failedSet.has(Number(q.id))));
        const t2 = shuffleArray(pool.filter((q) => !seenSet.has(Number(q.id)) && !failedSet.has(Number(q.id))));
        const t3 = shuffleArray(pool.filter((q) => seenSet.has(Number(q.id)) && !failedSet.has(Number(q.id))));
        selected = shuffleArray([...t1, ...t2, ...t3].slice(0, Math.min(count, pool.length)));
    } else {
        selected = shuffleArray(pool).slice(0, Math.min(count, pool.length));
    }

    const examFilterLabel = onlyIds
        ? 'Repaso de fallos'
        : (examCodes ? Array.from(examCodes).join(', ') : 'Todos los exámenes (Mezcla completa)');

    return {
        client_uuid: generateUuid(),
        device_origin: getDeviceOrigin(),
        mode,
        mode_label: payload.custom_label || cfg.label,
        exam_filter: examFilterLabel,
        penalty_enabled: penaltyEnabled,
        time_limit_minutes: timeLimit,
        total_questions: selected.length,
        started_at: new Date().toISOString().slice(0, 19),
        questions: selected,
    };
}

async function startQuickMode(mode) {
    await launchTest({ mode });
}

async function startCustomTest() {
    const examCodes = Array.from(document.querySelectorAll('.exam-cb:checked')).map((el) => el.value);
    if (examCodes.length === 0) {
        showToast('Selecciona al menos un examen oficial.');
        return;
    }
    const count = Number(document.getElementById('customCount').value || 25);
    const minVal = document.getElementById('customMinutes').value;
    await launchTest({
        mode: 'personalizado',
        count,
        exam_codes: examCodes,
        penalty_enabled: document.getElementById('customPenalty').checked,
        include_reserve: document.getElementById('customReserve').checked,
        prioritize_failed: document.getElementById('customPrioritize').checked,
        time_limit_minutes: minVal ? Number(minVal) : null,
    });
}

async function launchTest(payload) {
    const test = buildLocalTest(payload);
    if (!test) {
        showToast('No hay preguntas disponibles para el filtro seleccionado.');
        return;
    }

    stopTimer();
    state.activeTest = test;
    state.currentIdx = 0;
    state.answers = {};
    state.flagged = new Set();
    state.elapsedSeconds = 0;
    state.reviewData = null;

    document.getElementById('activeTestTabBtn').classList.remove('hidden');
    document.getElementById('activeTestTabBtn').textContent = `${test.mode_label} (${test.total_questions})`;
    document.getElementById('quizReviewView').classList.add('hidden');
    document.getElementById('quizActiveView').classList.remove('hidden');

    document.getElementById('runnerTitle').textContent = test.mode_label;
    document.getElementById('runnerSubtitle').textContent =
        `${test.exam_filter} · ${test.penalty_enabled ? 'Con penalización oficial' : 'Sin penalización'}`;

    switchTab('runner');
    renderActiveQuestion();
    startTimer();
}

/* ------------------------- Active Quiz Runner ------------------------- */
function startTimer() {
    updateTimerDisplay();
    state.timerHandle = setInterval(() => {
        state.elapsedSeconds += 1;
        updateTimerDisplay();
        if (state.activeTest?.time_limit_minutes) {
            const limitSec = state.activeTest.time_limit_minutes * 60;
            if (state.elapsedSeconds >= limitSec) {
                stopTimer();
                showToast('Tiempo finalizado. Corrigiendo examen...');
                submitActiveTest();
            }
        }
    }, 1000);
}

function stopTimer() {
    if (state.timerHandle) {
        clearInterval(state.timerHandle);
        state.timerHandle = null;
    }
}

function updateTimerDisplay() {
    const el = document.getElementById('runnerTimer');
    if (state.activeTest?.time_limit_minutes) {
        const remaining = Math.max(0, state.activeTest.time_limit_minutes * 60 - state.elapsedSeconds);
        el.textContent = `⏱ ${formatTime(remaining)}`;
        el.classList.toggle('warning', remaining <= 300);
    } else {
        el.textContent = `⏱ ${formatTime(state.elapsedSeconds)}`;
        el.classList.remove('warning');
    }
}

function renderActiveQuestion() {
    const test = state.activeTest;
    if (!test) return;
    const q = test.questions[state.currentIdx];
    const total = test.questions.length;
    const answeredCount = Object.values(state.answers).filter(Boolean).length;

    document.getElementById('runnerProgress').textContent = `${answeredCount} / ${total} respondidas`;
    document.getElementById('qNumberBadge').textContent = `Pregunta ${state.currentIdx + 1} de ${total}`;
    document.getElementById('qSourceBadge').textContent = `${q.exam_title} · Preg. #${q.question_number} (${q.section})`;

    const ctxBox = document.getElementById('qContextBox');
    if (q.context_text) {
        ctxBox.textContent = q.context_text;
        ctxBox.classList.remove('hidden');
    } else {
        ctxBox.classList.add('hidden');
    }

    document.getElementById('qText').textContent = q.question_text;

    const currentAns = state.answers[String(q.id)] || null;
    const optWrap = document.getElementById('qOptions');
    optWrap.innerHTML = q.options.map((opt) => `
        <button type="button" class="opt-btn ${currentAns === opt.key ? 'selected' : ''}" onclick="selectOption('${opt.key}')">
            <span class="opt-letter">${opt.key}</span>
            <span>${escapeHtml(opt.text)}</span>
        </button>
    `).join('');

    const flagBtn = document.getElementById('flagBtn');
    const isFlagged = state.flagged.has(q.id);
    flagBtn.textContent = isFlagged ? '⚑ Marcada como dudosa' : '⚑ Marcar dudosa';
    flagBtn.style.borderColor = isFlagged ? '#f59e0b' : '';

    document.getElementById('prevBtn').disabled = state.currentIdx === 0;
    const nextBtn = document.getElementById('nextBtn');
    nextBtn.textContent = state.currentIdx === total - 1 ? 'Finalizar y corregir ✓' : 'Siguiente →';

    const navGrid = document.getElementById('navGrid');
    navGrid.innerHTML = test.questions.map((item, idx) => {
        const classes = ['nav-cell'];
        if (idx === state.currentIdx) classes.push('current');
        if (state.flagged.has(item.id)) classes.push('flagged');
        else if (state.answers[String(item.id)]) classes.push('answered');
        return `<button type="button" class="${classes.join(' ')}" onclick="jumpToQuestion(${idx})">${idx + 1}</button>`;
    }).join('');
}

function selectOption(letter) {
    const q = state.activeTest.questions[state.currentIdx];
    state.answers[String(q.id)] = letter;
    renderActiveQuestion();
}

function clearCurrentAnswer() {
    const q = state.activeTest.questions[state.currentIdx];
    delete state.answers[String(q.id)];
    renderActiveQuestion();
}

function toggleFlagCurrent() {
    const q = state.activeTest.questions[state.currentIdx];
    if (state.flagged.has(q.id)) state.flagged.delete(q.id);
    else state.flagged.add(q.id);
    renderActiveQuestion();
}

function jumpToQuestion(idx) {
    state.currentIdx = idx;
    renderActiveQuestion();
}

function goQuestion(delta) {
    const total = state.activeTest.questions.length;
    if (delta > 0 && state.currentIdx === total - 1) {
        confirmSubmitTest();
        return;
    }
    state.currentIdx = Math.max(0, Math.min(total - 1, state.currentIdx + delta));
    renderActiveQuestion();
}

function confirmSubmitTest() {
    const total = state.activeTest.questions.length;
    const answered = Object.values(state.answers).filter(Boolean).length;
    const blank = total - answered;
    if (blank > 0 && !window.confirm(`Tienes ${blank} pregunta(s) sin responder. ¿Deseas finalizar y corregir ahora?`)) {
        return;
    }
    submitActiveTest();
}

async function submitActiveTest() {
    stopTimer();
    const test = state.activeTest;
    let correctCount = 0;
    let wrongCount = 0;
    let blankCount = 0;
    let rawScore = 0;

    const answerRecords = test.questions.map((q, idx) => {
        const sel = state.answers[String(q.id)] || null;
        let isCorrect = false;
        if (!sel) {
            blankCount += 1;
        } else if (sel === q.correct_option) {
            correctCount += 1;
            isCorrect = true;
            rawScore += 1.0;
        } else {
            wrongCount += 1;
            if (test.penalty_enabled) {
                rawScore -= 1.0 / (q.options.length - 1);
            }
        }
        return {
            question_id: q.id,
            position: idx + 1,
            selected_option: sel,
            is_correct: isCorrect,
        };
    });

    const total = test.questions.length;
    const clampedRaw = Math.max(0, rawScore);
    const sessionRecord = {
        client_uuid: test.client_uuid,
        device_origin: test.device_origin,
        mode: test.mode,
        mode_label: test.mode_label,
        exam_filter: test.exam_filter,
        penalty_enabled: test.penalty_enabled ? 1 : 0,
        time_limit_minutes: test.time_limit_minutes,
        total_questions: total,
        answered_count: correctCount + wrongCount,
        correct_count: correctCount,
        wrong_count: wrongCount,
        blank_count: blankCount,
        score_raw: Math.round(rawScore * 1000) / 1000,
        score_percent: total > 0 ? Math.round((clampedRaw / total) * 10000) / 100 : 0,
        score_over_10: total > 0 ? Math.round((clampedRaw / total) * 1000) / 100 : 0,
        duration_seconds: state.elapsedSeconds,
        started_at: test.started_at,
        finished_at: new Date().toISOString().slice(0, 19),
        answers: answerRecords,
        synced: false,
    };

    state.sessions.unshift(sessionRecord);
    state.activeTest = null;
    await persistLocalState();
    renderAllViews();
    updateConnectionIndicators();

    showReview(buildReviewPayload(sessionRecord));

    // Try silent sync to PC immediately if online
    const synced = await syncWithPc({ silent: true, includeBank: false });
    if (synced) {
        showToast(`Test corregido (${sessionRecord.score_over_10.toFixed(2)} / 10) y sincronizado con el PC.`);
    } else {
        showToast(`Test guardado en local (${sessionRecord.score_over_10.toFixed(2)} / 10). Pulsa 🔄 Sincronizar cuando conectes con el PC.`);
    }
}

/* ------------------------- Review Screen ------------------------- */
function buildReviewPayload(sessionRecord) {
    const qMap = new Map((state.bank.questions || []).map((q) => [Number(q.id), q]));
    const items = [];
    const failedIds = [];

    for (const ans of (sessionRecord.answers || [])) {
        const q = qMap.get(Number(ans.question_id));
        if (!q) continue;
        items.push({
            ...q,
            position: ans.position,
            selected_option: ans.selected_option,
            is_correct: Boolean(ans.is_correct),
        });
        if (ans.selected_option && !ans.is_correct) {
            failedIds.push(q.id);
        }
    }
    return { session: sessionRecord, items, failed_question_ids: failedIds };
}

function showReview(data) {
    state.reviewData = data;
    state.reviewFilter = 'all';

    document.getElementById('activeTestTabBtn').classList.remove('hidden');
    document.getElementById('activeTestTabBtn').textContent = 'Corrección';
    document.getElementById('quizActiveView').classList.add('hidden');
    document.getElementById('quizReviewView').classList.remove('hidden');

    const s = data.session;
    document.getElementById('reviewModeTag').textContent = s.mode_label;
    document.getElementById('reviewTitle').textContent = `Corrección — ${s.mode_label}`;
    document.getElementById('reviewMeta').textContent =
        `${formatIsoDate(s.finished_at)} · ${s.exam_filter} · ${s.penalty_enabled ? 'Con penalización oficial' : 'Sin penalización'}`;

    const scoreBox = document.getElementById('reviewScoreBox');
    scoreBox.classList.toggle('fail', Number(s.score_over_10) < 5);
    document.getElementById('reviewScore10').textContent = Number(s.score_over_10).toFixed(2);

    document.getElementById('resCorrect').textContent = s.correct_count;
    document.getElementById('resWrong').textContent = s.wrong_count;
    document.getElementById('resBlank').textContent = s.blank_count;
    document.getElementById('resRaw').textContent = `${Number(s.score_raw).toFixed(2)} / ${s.total_questions}`;
    document.getElementById('resDuration').textContent = formatTime(s.duration_seconds);

    const retryBtn = document.getElementById('retryFailedBtn');
    if (data.failed_question_ids.length > 0) {
        retryBtn.classList.remove('hidden');
        retryBtn.textContent = `Repetir solo los fallos (${data.failed_question_ids.length})`;
    } else {
        retryBtn.classList.add('hidden');
    }

    document.querySelectorAll('#reviewFilterPills .pill-btn').forEach((b, i) => b.classList.toggle('active', i === 0));
    renderReviewItems();
    switchTab('runner');
}

function setReviewFilter(filter, btn) {
    state.reviewFilter = filter;
    document.querySelectorAll('#reviewFilterPills .pill-btn').forEach((b) => b.classList.remove('active'));
    btn.classList.add('active');
    renderReviewItems();
}

function renderReviewItems() {
    const list = document.getElementById('reviewList');
    const items = (state.reviewData?.items || []).filter((item) => {
        if (state.reviewFilter === 'wrong') return item.selected_option !== null && !item.is_correct;
        if (state.reviewFilter === 'blank') return item.selected_option === null;
        if (state.reviewFilter === 'correct') return item.is_correct;
        return true;
    });

    if (items.length === 0) {
        list.innerHTML = `<div class="card muted">No hay preguntas en esta categoría.</div>`;
        return;
    }

    list.innerHTML = items.map((item) => {
        const cls = item.selected_option === null ? 'is-blank' : (item.is_correct ? 'is-ok' : 'is-err');
        const statusTxt = item.selected_option === null
            ? 'En blanco'
            : (item.is_correct ? '✓ Correcta' : `✕ Fallada (marcaste ${item.selected_option})`);
        return `
            <article class="review-item ${cls}">
                <div class="q-header" style="margin-bottom:0.5rem;">
                    <span class="q-badge">#${item.position} · ${statusTxt}</span>
                    <span class="q-source">${escapeHtml(item.exam_title)} · Preg. ${item.question_number}</span>
                </div>
                ${item.context_text ? `<div class="context-box">${escapeHtml(item.context_text)}</div>` : ''}
                <p style="margin:0 0 0.6rem;font-weight:600;">${escapeHtml(item.question_text)}</p>
                ${item.options.map((opt) => {
                    const ocls = ['rev-opt'];
                    if (opt.key === item.correct_option) ocls.push('correct');
                    else if (opt.key === item.selected_option) ocls.push('wrong-pick');
                    return `<div class="${ocls.join(' ')}"><strong>${opt.key})</strong> ${escapeHtml(opt.text)}</div>`;
                }).join('')}
            </article>
        `;
    }).join('');
}

async function retryFailedQuestions() {
    const ids = state.reviewData?.failed_question_ids || [];
    if (ids.length === 0) return;
    await launchTest({
        mode: 'personalizado',
        count: ids.length,
        only_question_ids: ids,
        penalty_enabled: false,
        custom_label: `Repaso de ${ids.length} fallos`,
    });
}

/* ------------------------- History (Local + Synced) ------------------------- */
function renderHistoryView() {
    const qMap = new Map((state.bank.questions || []).map((q) => [Number(q.id), q]));
    const perExamMap = new Map();

    for (const s of state.sessions) {
        for (const a of (s.answers || [])) {
            const q = qMap.get(Number(a.question_id));
            if (!q) continue;
            if (!perExamMap.has(q.exam_code)) {
                perExamMap.set(q.exam_code, { title: q.exam_title, answered: 0, correct: 0 });
            }
            const entry = perExamMap.get(q.exam_code);
            if (a.selected_option) {
                entry.answered += 1;
                if (a.is_correct) entry.correct += 1;
            }
        }
    }

    const perExamRows = Array.from(perExamMap.values());
    const perBody = document.getElementById('perExamTbody');
    if (perExamRows.length === 0) {
        perBody.innerHTML = `<tr><td colspan="4" class="muted">Todavía no has completado ningún test.</td></tr>`;
    } else {
        perBody.innerHTML = perExamRows.map((r) => {
            const pct = r.answered > 0 ? Math.round((r.correct / r.answered) * 1000) / 10 : 0;
            return `
                <tr>
                    <td><strong>${escapeHtml(r.title)}</strong></td>
                    <td>${r.answered}</td>
                    <td>${r.correct}</td>
                    <td><strong>${pct}%</strong></td>
                </tr>
            `;
        }).join('');
    }

    const histBody = document.getElementById('historyTbody');
    if (state.sessions.length === 0) {
        histBody.innerHTML = `<tr><td colspan="8" class="muted">Aún no hay tests guardados en el historial.</td></tr>`;
    } else {
        histBody.innerHTML = state.sessions.map((s) => {
            const isMob = s.device_origin === 'mobile';
            const badge = isMob
                ? '<span class="origin-badge origin-mobile">📱 Móvil</span>'
                : '<span class="origin-badge origin-pc">💻 PC</span>';
            const pend = !s.synced ? ' <span class="muted" title="Pendiente de sincronizar">⏳</span>' : '';
            return `
                <tr>
                    <td>${escapeHtml(formatIsoDate(s.finished_at))}${pend}</td>
                    <td>${badge}</td>
                    <td><strong>${escapeHtml(s.mode_label)}</strong></td>
                    <td class="muted">${escapeHtml(s.exam_filter)}</td>
                    <td><span class="accent-emerald">${s.correct_count}✓</span> · <span style="color:#fb7185">${s.wrong_count}✕</span> · ${s.blank_count}○</td>
                    <td><strong>${Number(s.score_over_10).toFixed(2)} / 10</strong></td>
                    <td>${formatTime(s.duration_seconds)}</td>
                    <td>
                        <div class="btn-row">
                            <button class="btn btn-ghost btn-sm" onclick="openHistoryDetail('${escapeHtml(s.client_uuid)}')">Ver corrección</button>
                            <button class="btn btn-danger btn-sm" onclick="deleteHistorySession('${escapeHtml(s.client_uuid)}')">Borrar</button>
                        </div>
                    </td>
                </tr>
            `;
        }).join('');
    }
}

function openHistoryDetail(clientUuid) {
    const found = state.sessions.find((s) => s.client_uuid === clientUuid);
    if (!found) return;
    showReview(buildReviewPayload(found));
}

async function deleteHistorySession(clientUuid) {
    if (!window.confirm('¿Eliminar este test del historial?')) return;
    state.sessions = state.sessions.filter((s) => s.client_uuid !== clientUuid);
    if (!state.deletedUuids.includes(clientUuid)) {
        state.deletedUuids.push(clientUuid);
    }
    await persistLocalState();
    renderAllViews();
    updateConnectionIndicators();
    await syncWithPc({ silent: true, includeBank: false });
    showToast('Registro eliminado del historial.');
}

/* ------------------------- Official Question Bank (Works 100% Offline) ------------------------- */
function debouncedBankSearch() {
    clearTimeout(state.bankDebounce);
    state.bankDebounce = setTimeout(() => loadBankPage(1), 200);
}

function loadBankPage(page) {
    const examCode = document.getElementById('bankExamFilter').value;
    const qNorm = normalizeStr(document.getElementById('bankSearchInput').value.trim());
    const perPage = 20;

    const filtered = (state.bank.questions || []).filter((item) => {
        if (examCode && item.exam_code !== examCode) return false;
        if (!qNorm) return true;
        if (normalizeStr(item.question_text).includes(qNorm)) return true;
        return item.options.some((o) => normalizeStr(o.text).includes(qNorm));
    });

    const total = filtered.length;
    const totalPages = Math.max(1, Math.ceil(total / perPage));
    const safePage = Math.max(1, Math.min(page, totalPages));
    const slice = filtered.slice((safePage - 1) * perPage, safePage * perPage);

    state.bankPage = safePage;
    state.bankTotalPages = totalPages;
    state.bankItems = slice;

    document.getElementById('bankCountLabel').textContent = `Mostrando ${slice.length} de ${total} preguntas oficiales`;
    document.getElementById('bankPageLabel').textContent = `Página ${safePage} de ${totalPages}`;
    document.getElementById('bankPrevBtn').disabled = safePage <= 1;
    document.getElementById('bankNextBtn').disabled = safePage >= totalPages;

    renderBankItems();
}

function changeBankPage(delta) {
    const next = state.bankPage + delta;
    if (next >= 1 && next <= state.bankTotalPages) loadBankPage(next);
}

function renderBankItems() {
    const showAns = document.getElementById('bankShowAnswers').checked;
    const wrap = document.getElementById('bankList');
    if (state.bankItems.length === 0) {
        wrap.innerHTML = `<div class="card muted">No se encontraron preguntas oficiales con ese filtro.</div>`;
        return;
    }
    wrap.innerHTML = state.bankItems.map((item) => `
        <article class="review-item">
            <div class="q-header" style="margin-bottom:0.5rem;">
                <span class="q-badge">${escapeHtml(item.exam_code)} · Preg. #${item.question_number} (${escapeHtml(item.section)})</span>
                <span class="q-source">${escapeHtml(item.exam_title)}</span>
            </div>
            ${item.context_text ? `<div class="context-box">${escapeHtml(item.context_text)}</div>` : ''}
            <p style="margin:0 0 0.6rem;font-weight:600;">${escapeHtml(item.question_text)}</p>
            ${item.options.map((opt) => {
                const isCorr = showAns && opt.key === item.correct_option;
                return `<div class="rev-opt ${isCorr ? 'correct' : ''}"><strong>${opt.key})</strong> ${escapeHtml(opt.text)} ${isCorr ? ' ✓' : ''}</div>`;
            }).join('')}
        </article>
    `).join('');
}

/* ------------------------- Mobile QR Modal & Install Modal ------------------------- */
async function openMobileModal() {
    const modal = document.getElementById('mobileModal');
    modal.classList.remove('hidden');

    const qrWrap = document.getElementById('mobileQrWrap');
    const urlInput = document.getElementById('mobileUrlInput');
    const statusBox = document.getElementById('syncStatusBox');

    urlInput.value = state.pcUrl || 'http://192.168.1.X:5050';
    statusBox.textContent = state.onlineToPc
        ? `🟢 Conectado al PC (${state.pcUrl}). Última sincronización: ${formatIsoDate(state.lastSyncedAt)}.`
        : '🟠 Sin conexión con el PC ahora mismo. Inicia la app en el PC en el mismo Wi-Fi y pulsa "Guardar y Sincr.".';

    try {
        const res = await fetch(apiUrl('/api/network-info'));
        if (res.ok) {
            const info = await res.json();
            urlInput.value = info.mobile_url;
            qrWrap.classList.remove('hidden');
            document.getElementById('mobileQrImg').src = `${apiUrl(info.qr_url)}?t=${Date.now()}`;
        } else {
            qrWrap.classList.add('hidden');
        }
    } catch {
        qrWrap.classList.add('hidden');
    }
}

function closeMobileModal() {
    document.getElementById('mobileModal').classList.add('hidden');
}

async function savePcUrlAndSync() {
    const raw = document.getElementById('mobileUrlInput').value.trim().replace(/\/+$/, '');
    if (!raw.startsWith('http://') && !raw.startsWith('https://')) {
        showToast('Introduce una URL válida (ej: http://192.168.1.50:5050).');
        return;
    }
    state.pcUrl = raw;
    await persistLocalState();
    const ok = await syncWithPc({ silent: false, includeBank: false });
    if (ok) openMobileModal();
}

async function copyMobileUrl() {
    const input = document.getElementById('mobileUrlInput');
    try {
        await navigator.clipboard.writeText(input.value);
        showToast('Enlace copiado al portapapeles.');
    } catch {
        input.select();
        document.execCommand('copy');
        showToast('Enlace copiado.');
    }
}

function openInstallModal() {
    const modal = document.getElementById('installModal');
    modal.classList.remove('hidden');
    const hint = document.getElementById('installPlatformHint');
    const nativeBtn = document.getElementById('nativeInstallBtn');

    if (state.deferredInstallPrompt) {
        nativeBtn.classList.remove('hidden');
        hint.innerHTML = 'Tu navegador permite instalar la aplicación directamente con un clic.';
    } else if (/iPhone|iPad|iPod/i.test(navigator.userAgent)) {
        nativeBtn.classList.add('hidden');
        hint.innerHTML = 'En Safari (iPhone/iPad): pulsa el botón <strong>Compartir (⬆)</strong> abajo y selecciona <strong>"Añadir a pantalla de inicio"</strong>.';
    } else if (/Android/i.test(navigator.userAgent)) {
        nativeBtn.classList.add('hidden');
        hint.innerHTML = 'En Chrome/Edge (Android): pulsa el menú <strong>⋮</strong> arriba a la derecha y selecciona <strong>"Añadir a pantalla de inicio"</strong> o <strong>"Instalar aplicación"</strong>.';
    } else {
        nativeBtn.classList.add('hidden');
        hint.innerHTML = 'Abre el código QR desde tu móvil y selecciona <strong>"Añadir a pantalla de inicio"</strong> en el menú del navegador, o descarga abajo la versión 100% offline.';
    }
}

function closeInstallModal() {
    document.getElementById('installModal').classList.add('hidden');
}

function dismissInstallBanner() {
    document.getElementById('mobileInstallBanner').classList.add('hidden');
}

async function promptInstallPwa() {
    if (!state.deferredInstallPrompt) return;
    state.deferredInstallPrompt.prompt();
    await state.deferredInstallPrompt.userChoice;
    state.deferredInstallPrompt = null;
    document.getElementById('nativeInstallBtn')?.classList.add('hidden');
}

function downloadAndroidApk() {
    if (!state.pcUrl) {
        showToast('Conecta primero con el PC para descargar el APK.');
        return;
    }
    window.location.href = apiUrl('/api/download-apk');
    showToast('Descargando Oposiciones_C1_Informatica.apk... Pulsa sobre el archivo descargado para instalar.');
}

function openInstalledAndroidApp() {
    const targetPc = (state.pcUrl || window.location.origin || '').replace(/\/+$/, '');
    if (!targetPc.startsWith('http')) {
        showToast('No se detectó la dirección del PC.');
        return;
    }
    window.location.href = `c1opos://sync?pc=${encodeURIComponent(targetPc)}`;
}

// Called natively by Android MainActivity.java when opened via c1opos://sync?pc=...
window.receivePcSyncFromAndroid = async function (pcUrl) {
    const cleaned = String(pcUrl || '').trim().replace(/\/+$/, '');
    if (!cleaned.startsWith('http://') && !cleaned.startsWith('https://')) return;
    state.pcUrl = cleaned;
    await persistLocalState();
    showToast(`Conectando con PC (${cleaned})...`);
    await syncWithPc({ silent: false, includeBank: false });
};

function downloadOfflineMobileApp() {
    if (!state.pcUrl) {
        showToast('Conecta primero con el PC para descargar la copia offline actualizada.');
        return;
    }
    window.location.href = apiUrl('/api/download-offline-app');
    showToast('Descargando Oposiciones_C1_Informatica_Movil.html con tus 698 preguntas y tu historial...');
}

window.addEventListener('beforeinstallprompt', (e) => {
    e.preventDefault();
    state.deferredInstallPrompt = e;
});

if ('serviceWorker' in navigator && !state.isStandaloneFile) {
    window.addEventListener('load', () => {
        navigator.serviceWorker.register('/sw.js').catch(() => {});
    });
}

// Keyboard shortcuts during active test
window.addEventListener('keydown', (e) => {
    if (!state.activeTest) return;
    if (e.key === 'ArrowRight') goQuestion(1);
    else if (e.key === 'ArrowLeft') goQuestion(-1);
    else if (['a', 'b', 'c', 'd', 'A', 'B', 'C', 'D'].includes(e.key)) {
        const key = e.key.toUpperCase();
        const q = state.activeTest.questions[state.currentIdx];
        if (q.options.some((o) => o.key === key)) selectOption(key);
    }
});

/* ------------------------- Boot ------------------------- */
async function bootApp() {
    await loadLocalState();
    renderAllViews();
    updateConnectionIndicators();

    if (state.isAndroidApk) {
        document.getElementById('installAppBtn')?.classList.add('hidden');
        document.getElementById('mobileInstallBanner')?.classList.add('hidden');
    }

    const params = new URLSearchParams(window.location.search);
    const fromQr = params.get('from') === 'qr' || params.get('sync') === '1';

    if (!state.isAndroidApk && (fromQr || state.isMobileDevice)) {
        const isStandaloneDisplay = window.matchMedia('(display-mode: standalone)').matches || window.navigator.standalone;
        if (!isStandaloneDisplay && !state.isStandaloneFile) {
            document.getElementById('mobileInstallBanner').classList.remove('hidden');
        }
    }

    // Always try bidirectional sync on startup (silent unless explicitly triggered by QR scan)
    await syncWithPc({ silent: !fromQr, includeBank: !state.bank.questions.length });

    // Clean ?sync=1&from=qr from URL bar without reload
    if (fromQr && window.history && window.history.replaceState) {
        window.history.replaceState({}, '', window.location.pathname);
    }
}

bootApp();
