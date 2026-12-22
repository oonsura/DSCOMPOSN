"""
แม่แบบโค้ด DSGame SDK, AI Prompt ต้นแบบ และข้อมูลเริ่มต้นของเกมกิจกรรมทั้งหมด (MasterLogic, Position X, Trophy Line, Fruit Basket)
"""

DSGAME_AI_PROMPT_TEMPLATE = """กรุณาเขียนโค้ดเกมกิจกรรมห้องเรียนภาษาไทยสำหรับระบบ DS-COMPOSN (ผู้เล่น ~50 คนพร้อมกัน)
โดยแยกโค้ดเป็น 3 ส่วน:
1) โค้ดหน้าครู (Staff HTML + <script>)
2) โค้ดหน้านักเรียน (Student HTML + <script>)
3) กติกาเกม (HTML สั้นๆ)

ข้อกำหนดระบบ sandboxed iframe & window.DSGame SDK (v2):
- รันใน `<iframe sandbox="allow-scripts">` ที่มี Bootstrap 5 (CSS) พร้อมใช้งานแล้ว (ไม่ต้องโหลด external CDN)
- ห้ามเรียก `fetch` หรือ `localStorage` เอง ให้ใช้เมธอดของ `window.DSGame` ทั้งหมด (`DSGame.version === 2`)
- **ความปลอดภัยสำคัญ**: ห้ามเก็บเฉลย, คีย์ลับ, หรือไพ่/บทบาทลับของแต่ละคนไว้ใน `publicState` (เพราะนักเรียนเปิดดูได้) — ให้ใช้ `secretState` (เฉพาะครู) หรือ `setPlayerState` / `setPlayersState` (เห็นเฉพาะเจ้าตัว) แทน
- ตัวแปรที่มีให้ใน `DSGame` (อัปเดตผ่าน `DSGame.onUpdate(ctx => { ... })`):
  - `ctx.role`: `'staff'` | `'student'`
  - `ctx.staticBase`: URL หลักของเว็บ เช่น `${DSGame.staticBase}/static/...`
  - `ctx.session`: `{id, title, mode ('solo'|'group'), status ('waiting'|'playing'|'finished'), current_round, round_locked, countdown_active, countdown_remaining_ms, logged_in_ready_count}` (เมื่อหมดเวลา countdown เซิร์ฟเวอร์จะตั้ง `round_locked = true` ให้อัตโนมัติ)
  - `ctx.me`: `{id, code, full_name, nickname, group_id, group_name, is_enrolled, waiting_next_game}` (สำหรับนักเรียน; ครูเป็น `null`)
  - `ctx.myPrivate`: JSON ข้อมูลลับเฉพาะผู้เล่นคนนี้ (`role === 'student'`; ครูเป็น `null`)
  - `ctx.playerStates`: `{[userId]: stateObj}` (เฉพาะ `role === 'staff'`; นักเรียนเป็น `null`)
  - `ctx.players`: `[{id, code, full_name, nickname, group_id, group_name}]`
  - `ctx.state`: JSON สถานะสาธารณะ (ทุกคนเห็นร่วมกัน; สูงสุด 256 KB)
  - `ctx.secret`: JSON สถานะลับเฉพาะครู (เฉพาะ `role === 'staff'`; นักเรียนจะได้ `null`)
  - `ctx.submissions`: `[{user_id, code, full_name, group_id, group_name, round_number, payload, submitted_at}]` (คำตอบแบบ 1 ครั้ง/รอบ — ครูเห็นทุกคน; นักเรียนเห็นเฉพาะของตนเอง)
  - `ctx.mySubmission`: `{round_number, payload, submitted_at} | null`
  - `ctx.submittedCount`: จำนวนคนที่ส่งคำตอบหลักใน `current_round` แล้ว
  - `ctx.actions` / `ctx.myActions`: `[{id, user_id, code, full_name, group_id, group_name, round_number, action_type, payload, created_at}]` (log การกระทำแบบส่งได้หลายครั้งต่อรอบ — ครูเห็นทุกคน; นักเรียนเห็นเฉพาะของตนเอง)
  - `ctx.actionCount`: จำนวน action ทั้งหมดใน `current_round`
  - `ctx.leaderboard`: `[{user_id, code, name, group_id, group_name, score, meta, is_me}]` (คะแนนถาวรเรียงจากมากไปน้อย ใช้ส่งให้ `DSGame.renderTop20` ได้ทันที)
  - `ctx.chat`: `{enabled, title, messages: [{id, user_id, code, nickname, message, time}]}`
- คำสั่งฝั่งครู (คืนค่า Promise):
  - `await DSGame.startSession()` -> ล็อกรายชื่อผู้ที่ Login ต้นเกม และเปลี่ยนเป็น `playing` รอบที่ 1
  - `await DSGame.setState({publicState, secretState, currentRound, roundLocked, status})` -> อัปเดตกระดาน/คะแนนขึ้นทุกเครื่อง (เปลี่ยน `currentRound` จะปลดล็อก `roundLocked` ให้อัตโนมัติ)
  - `await DSGame.setPlayerState(userId, privateState)` / `await DSGame.setPlayersState(statesMap, replace)` -> แจกไพ่/บทบาท/ข้อมูลลับเฉพาะตัวให้นักเรียนแต่ละคน
  - `await DSGame.getSubmissions(round)` / `await DSGame.clearSubmissions(round)` -> ดึง/ล้างคำตอบแบบ 1 ครั้ง/รอบ
  - `await DSGame.getActions(round, sinceId)` / `await DSGame.clearActions(round)` -> ดึง/ล้างรายการ action แบบหลายครั้ง/รอบ
  - `await DSGame.addScores(updates)` -> สะสมคะแนนถาวร (`{userId: delta}` หรือ `[{user_id, delta, set_score, meta}]`) / `await DSGame.resetScores()`
  - `await DSGame.startCountdown(seconds)` / `await DSGame.cancelCountdown()`
  - `await DSGame.clearChat()` / `await DSGame.finishSession()`
- คำสั่งฝั่งนักเรียน (คืนค่า Promise):
  - `await DSGame.submit(payload, round)` -> ส่งคำตอบลับแบบ 1 ครั้ง/รอบ (แก้ไขทับได้ในรอบนั้น)
  - `await DSGame.sendAction(actionType, payload, round)` -> ส่งการกระทำแบบหลายจังหวะ/หลายครั้งต่อรอบ (append-only)
  - `await DSGame.sendChat(message)` -> ส่งข้อความเข้าห้องแชท (แยกกลุ่มอัตโนมัติในโหมดกลุ่ม)
- Helper UI:
  - `DSGame.esc(text)` -> escape HTML ป้องกัน XSS
  - `DSGame.renderTop20(el, rows)` -> แสดงตาราง TOP 20 แบบ 4 คอลัมน์ × 5 คน (`rows`: `[{code, name, score, delta}]` หรือ `ctx.leaderboard`)

กติกาเกมที่ต้องการสร้าง:
[พิมพ์กติกาเกมที่คุณต้องการตรงนี้ เช่น เกมทายใจตัวเลข / เกมเป่ายิ้งฉุบคะแนนทวีคูณ ฯลฯ]
"""

STARTER_SDK_TEMPLATE = {
    'staff_code': """<div id="app" class="container-fluid py-2"></div>
<script>
DSGame.onUpdate(function(ctx) {
  var el = document.getElementById('app');
  var st = ctx.state || {};
  var sess = ctx.session;
  if (sess.status === 'waiting') {
    el.innerHTML = '<div class="alert alert-info d-flex justify-content-between align-items-center">' +
      '<div><strong>รอเริ่มเกม</strong> — นักเรียน Login พร้อมเล่น <b>' + (sess.logged_in_ready_count || 0) + '</b> คน</div>' +
      '<button class="btn btn-primary btn-sm" id="btnStart">เริ่มเกมรอบที่ 1</button></div>';
    document.getElementById('btnStart').onclick = async function() {
      await DSGame.startSession();
      await DSGame.setState({ publicState: { phase: 'open', scores: {}, lastResult: null }, currentRound: 1 });
    };
    return;
  }
  var phase = st.phase || 'open';
  var scores = st.scores || {};
  var html = '<div class="d-flex flex-wrap gap-2 align-items-center mb-3">' +
    '<span class="badge bg-primary">รอบที่ ' + sess.current_round + '</span>' +
    '<span class="badge bg-secondary">ส่งแล้ว ' + ctx.submittedCount + ' / ' + ctx.players.length + ' คน</span>' +
    (phase === 'open' && sess.status === 'playing'
      ? '<button class="btn btn-danger btn-sm ms-auto" id="btnClose">ปิดรอบ &amp; คิดคะแนน</button>'
      : (sess.status === 'playing' ? '<button class="btn btn-success btn-sm ms-auto" id="btnNext">เปิดรอบถัดไป</button>' : '<span class="badge bg-dark ms-auto">จบเกม</span>')) +
    '</div>';
  if (st.lastResult) {
    html += '<div class="alert alert-success py-2 small">' + DSGame.esc(st.lastResult) + '</div>';
  }
  html += '<div id="lbBox"></div>';
  el.innerHTML = html;

  var rows = Object.keys(scores).filter(function(uid) { return scores[uid] > 0; }).map(function(uid) {
    var p = ctx.players.find(function(x) { return String(x.id) === String(uid); }) || { code: uid, full_name: '' };
    return { code: p.code, name: p.full_name, score: scores[uid] };
  });
  DSGame.renderTop20(document.getElementById('lbBox'), rows);

  var btnClose = document.getElementById('btnClose');
  if (btnClose) btnClose.onclick = async function() {
    var subs = await DSGame.getSubmissions(sess.current_round);
    var nextScores = Object.assign({}, scores);
    var sum = 0;
    subs.forEach(function(s) { sum += Number((s.payload && s.payload.num) || 0); });
    var avg = subs.length ? (sum / subs.length) : 0;
    var best = null, minDiff = 1e9;
    subs.forEach(function(s) {
      var d = Math.abs(Number((s.payload && s.payload.num) || 0) - avg);
      if (d < minDiff) { minDiff = d; best = s; }
    });
    if (best) nextScores[best.user_id] = (nextScores[best.user_id] || 0) + 10;
    await DSGame.setState({
      publicState: {
        phase: 'closed',
        scores: nextScores,
        lastResult: best ? ('ค่าเฉลี่ย ' + avg.toFixed(1) + ' — ใกล้สุด: ' + best.code + ' (+10 คะแนน)') : 'ยังไม่มีผู้ส่งคำตอบ'
      }
    });
  };
  var btnNext = document.getElementById('btnNext');
  if (btnNext) btnNext.onclick = async function() {
    await DSGame.setState({
      publicState: { phase: 'open', scores: scores, lastResult: st.lastResult },
      currentRound: sess.current_round + 1
    });
  };
});
</script>""",
    'student_code': """<div id="app" class="container-fluid py-2"></div>
<script>
DSGame.onUpdate(function(ctx) {
  var el = document.getElementById('app');
  var sess = ctx.session;
  var st = ctx.state || {};
  if (sess.status === 'waiting') {
    el.innerHTML = '<div class="alert alert-info">รอครูเริ่มเกมรอบที่ 1...</div>';
    return;
  }
  if (ctx.me && ctx.me.waiting_next_game) {
    el.innerHTML = '<div class="alert alert-warning">เกมนี้เริ่มไปแล้ว กรุณารอรอบเกมถัดไป</div>';
    return;
  }
  var html = '<div class="mb-2"><span class="badge bg-primary">รอบที่ ' + sess.current_round + '</span></div>';
  if ((st.phase || 'open') === 'open' && sess.status === 'playing') {
    var cur = ctx.mySubmission && ctx.mySubmission.payload ? ctx.mySubmission.payload.num : '';
    html += '<div class="card p-3 mb-3">' +
      '<label class="form-label fw-bold">เลือกตัวเลข 1–100 (ทายใกล้ค่าเฉลี่ยห้องรับ +10 คะแนน)</label>' +
      '<div class="input-group"><input id="inpNum" type="number" min="1" max="100" class="form-control" value="' + DSGame.esc(cur) + '">' +
      '<button id="btnSend" class="btn btn-primary">ส่งคำตอบ</button></div></div>';
  }
  if (st.lastResult) {
    html += '<div class="alert alert-success py-2 small">' + DSGame.esc(st.lastResult) + '</div>';
  }
  html += '<div id="lbBox"></div>';
  el.innerHTML = html;

  var scores = st.scores || {};
  var rows = Object.keys(scores).filter(function(uid) { return scores[uid] > 0; }).map(function(uid) {
    var p = ctx.players.find(function(x) { return String(x.id) === String(uid); }) || { code: uid, full_name: '' };
    return { code: p.code, name: p.full_name, score: scores[uid], is_me: ctx.me && String(p.id) === String(ctx.me.id) };
  });
  DSGame.renderTop20(document.getElementById('lbBox'), rows);

  var btn = document.getElementById('btnSend');
  if (btn) btn.onclick = async function() {
    var v = parseInt(document.getElementById('inpNum').value, 10);
    if (!v || v < 1 || v > 100) return alert('กรุณากรอกเลข 1-100');
    await DSGame.submit({ num: v });
  };
});
</script>""",
    'rules_html': '<p>ผู้เล่นทายตัวเลข 1–100 แบบลับ คนที่ใกล้ค่าเฉลี่ยของทั้งห้องที่สุดในรอบนั้นได้รับ +10 คะแนน (ผู้ที่ได้ 0 คะแนนยังไม่แสดงใน TOP 20)</p>',
}


# -----------------------------------------------------------------------------
# โค้ดต้นแบบพร้อมเล่นจริงบน DSGame SDK สำหรับทั้ง 4 เกมเดิมในระบบ
# UI และกลไกจำลองให้ใกล้เคียงหน้าจอครู/นักเรียนจริงมากที่สุด
# -----------------------------------------------------------------------------
MASTERLOGIC_STAFF_CODE = """<style>
  .ml-peg-btn{width:40px;height:40px;border-radius:50%;border:2px solid #475569;box-shadow:inset 0 2px 4px rgba(255,255,255,.45),0 2px 4px rgba(0,0,0,.15);cursor:pointer;transition:transform .12s}
  .ml-peg-btn:hover:not(:disabled){transform:scale(1.08)}
  .ml-guess-slot{width:44px;height:44px;border-radius:50%;border:2px dashed #94a3b8;display:inline-flex;align-items:center;justify-content:center;cursor:pointer;background:#f8fafc;font-weight:700}
  .ml-guess-slot.active-slot{border:3px solid #1a73e8;box-shadow:0 0 0 3px rgba(26,115,232,.2)}
  .ml-hist-peg{width:30px;height:30px;border-radius:50%;display:inline-block;border:2px solid #64748b;box-shadow:inset 0 1px 3px rgba(255,255,255,.45)}
</style>
<div id="mlStaffApp" class="container-fluid py-2"></div>
<script>
var ML_COLORS = [
  { key:'red', label:'แดง', hex:'#e53935', text:'#ffffff', border:'#b71c1c' },
  { key:'blue', label:'น้ำเงิน', hex:'#1e88e5', text:'#ffffff', border:'#0d47a1' },
  { key:'yellow', label:'เหลือง', hex:'#fdd835', text:'#212529', border:'#f9a825' },
  { key:'green', label:'เขียว', hex:'#43a047', text:'#ffffff', border:'#1b5e20' },
  { key:'purple', label:'ม่วง', hex:'#8e24aa', text:'#ffffff', border:'#4a148c' },
  { key:'pink', label:'ชมพู', hex:'#f06292', text:'#ffffff', border:'#ad1457' },
  { key:'white', label:'ขาว', hex:'#ffffff', text:'#212529', border:'#90a4ae' },
  { key:'orange', label:'ส้ม', hex:'#fb8c00', text:'#ffffff', border:'#e65100' }
];
var ML_MAP = {}; ML_COLORS.forEach(function(c){ ML_MAP[c.key] = c; });
var _mlSlots = 4, _mlPickIdx = 0, _mlSecretDraft = ['red','blue','yellow','green'], _mlEvalBusy = false;

function mlEval(secret, guess) {
  var exact = 0, sLeft = [], gLeft = [];
  for (var i = 0; i < secret.length; i++) {
    if (guess[i] === secret[i]) exact++;
    else { sLeft.push(secret[i]); gLeft.push(guess[i]); }
  }
  var partial = 0;
  gLeft.forEach(function(c) {
    var idx = sLeft.indexOf(c);
    if (idx >= 0) { partial++; sLeft.splice(idx, 1); }
  });
  return { exact: exact, partial: partial };
}
function mlRandomCode(n) {
  var pool = ML_COLORS.slice(0, n === 4 ? 6 : 8), out = [];
  for (var i = 0; i < n; i++) out.push(pool[Math.floor(Math.random() * pool.length)].key);
  return out;
}

DSGame.onUpdate(function(ctx) {
  var el = document.getElementById('mlStaffApp');
  var sess = ctx.session;
  var st = ctx.state || {};
  var sec = ctx.secret || {};

  if (sess.status === 'waiting') {
    var pal = ML_COLORS.slice(0, _mlSlots === 4 ? 6 : 8);
    var slotsHtml = '';
    for (var i = 0; i < _mlSlots; i++) {
      var c = ML_MAP[_mlSecretDraft[i]] || ML_COLORS[0];
      slotsHtml += '<button type="button" class="ml-guess-slot js-ml-sslot ' + (i === _mlPickIdx ? 'active-slot' : '') + '" data-i="' + i + '" style="background:' + c.hex + ';border-style:solid;border-color:' + c.border + '"></button>';
    }
    var palHtml = pal.map(function(c) {
      return '<button type="button" class="ml-peg-btn js-ml-spal" data-k="' + c.key + '" title="' + c.label + '" style="background:' + c.hex + ';border-color:' + c.border + '"></button>';
    }).join('');
    el.innerHTML = '<div class="card border-primary shadow-sm">' +
      '<div class="card-header bg-primary bg-opacity-10 fw-bold d-flex flex-wrap justify-content-between align-items-center gap-2">' +
        '<span><i class="bi bi-grid-3x2-gap-fill text-primary me-1"></i>สร้างรอบ MasterLogic &amp; ตั้งรหัสสีลับ</span>' +
        '<span class="badge bg-info text-dark">พร้อมเล่น ' + (sess.logged_in_ready_count || 0) + ' คน</span>' +
      '</div>' +
      '<div class="card-body">' +
        '<div class="mb-3 d-flex flex-wrap gap-2 align-items-center">' +
          '<span class="small fw-bold">จำนวนช่องรหัสลับ:</span>' +
          '<button type="button" class="btn btn-sm js-ml-n ' + (_mlSlots === 4 ? 'btn-primary' : 'btn-outline-secondary') + '" data-n="4">4 ช่อง (6 สี)</button>' +
          '<button type="button" class="btn btn-sm js-ml-n ' + (_mlSlots === 6 ? 'btn-primary' : 'btn-outline-secondary') + '" data-n="6">6 ช่อง (8 สี)</button>' +
        '</div>' +
        '<div class="small fw-semibold mb-2">รหัสสีลับที่ตั้งไว้ (คลิกช่องแล้วเลือกสี หรือกดสุ่ม):</div>' +
        '<div class="d-flex flex-wrap align-items-center gap-2 mb-3">' + slotsHtml +
          '<button type="button" id="btnMlRand" class="btn btn-sm btn-outline-secondary ms-2"><i class="bi bi-shuffle me-1"></i>สุ่มรหัส</button>' +
        '</div>' +
        '<div class="d-flex flex-wrap gap-2 mb-3">' + palHtml + '</div>' +
        '<button type="button" id="btnStartML" class="btn btn-success fw-bold"><i class="bi bi-play-fill me-1"></i>เริ่มเกม MasterLogic</button>' +
      '</div></div>';

    el.querySelectorAll('.js-ml-n').forEach(function(b) {
      b.onclick = function() {
        _mlSlots = parseInt(b.getAttribute('data-n'), 10);
        _mlPickIdx = 0;
        _mlSecretDraft = mlRandomCode(_mlSlots);
        DSGame.onUpdate.__last && el;
        // re-render via lightweight event
        el.querySelectorAll('.js-ml-n').forEach(function(x){ x.className = 'btn btn-sm js-ml-n ' + (parseInt(x.getAttribute('data-n'),10)===_mlSlots?'btn-primary':'btn-outline-secondary'); });
        document.getElementById('btnMlRand').click();
      };
    });
    el.querySelectorAll('.js-ml-sslot').forEach(function(b) {
      b.onclick = function() {
        _mlPickIdx = parseInt(b.getAttribute('data-i'), 10);
        el.querySelectorAll('.js-ml-sslot').forEach(function(x, idx){ x.classList.toggle('active-slot', idx === _mlPickIdx); });
      };
    });
    el.querySelectorAll('.js-ml-spal').forEach(function(b) {
      b.onclick = function() {
        _mlSecretDraft[_mlPickIdx] = b.getAttribute('data-k');
        var c = ML_MAP[_mlSecretDraft[_mlPickIdx]];
        var slotEl = el.querySelectorAll('.js-ml-sslot')[_mlPickIdx];
        if (slotEl) { slotEl.style.background = c.hex; slotEl.style.borderColor = c.border; }
        _mlPickIdx = (_mlPickIdx + 1) % _mlSlots;
        el.querySelectorAll('.js-ml-sslot').forEach(function(x, idx){ x.classList.toggle('active-slot', idx === _mlPickIdx); });
      };
    });
    document.getElementById('btnMlRand').onclick = function() {
      _mlSecretDraft = mlRandomCode(_mlSlots);
      var slotsBox = el.querySelector('.d-flex.flex-wrap.align-items-center.gap-2.mb-3');
      var curSlots = el.querySelectorAll('.js-ml-sslot');
      if (curSlots.length !== _mlSlots) {
        // rebuild slots & palette count cleanly
        var newHtml = '';
        for (var j = 0; j < _mlSlots; j++) {
          var cc = ML_MAP[_mlSecretDraft[j]];
          newHtml += '<button type="button" class="ml-guess-slot js-ml-sslot ' + (j === 0 ? 'active-slot' : '') + '" data-i="' + j + '" style="background:' + cc.hex + ';border-style:solid;border-color:' + cc.border + '"></button>';
        }
        var btnR = document.getElementById('btnMlRand');
        curSlots.forEach(function(n){ n.remove(); });
        btnR.insertAdjacentHTML('beforebegin', newHtml);
        el.querySelectorAll('.js-ml-sslot').forEach(function(b) {
          b.onclick = function() {
            _mlPickIdx = parseInt(b.getAttribute('data-i'), 10);
            el.querySelectorAll('.js-ml-sslot').forEach(function(x, idx){ x.classList.toggle('active-slot', idx === _mlPickIdx); });
          };
        });
      } else {
        curSlots.forEach(function(sb, idx) {
          var cc = ML_MAP[_mlSecretDraft[idx]];
          sb.style.background = cc.hex; sb.style.borderColor = cc.border;
        });
      }
    };
    document.getElementById('btnStartML').onclick = async function() {
      await DSGame.startSession();
      await DSGame.setState({
        publicState: { slots: _mlSlots, history: {}, solved: {}, showSecret: false, showScoreboard: false },
        secretState: { code: _mlSecretDraft.slice(0, _mlSlots) },
        currentRound: 1
      });
    };
    return;
  }

  var code = sec.code || ['red','blue','yellow','green'];
  var slotsN = st.slots || code.length || 4;
  var hist = st.history || {};
  var solvedMap = st.solved || {};

  // ตรวจคำตอบใหม่จากนักเรียนอัตโนมัติ (เหมือนระบบจริงที่ตรวจทันทีหลังส่ง)
  var subs = ctx.submissions || [];
  var needsSync = false;
  var nextHist = Object.assign({}, hist);
  var nextSolved = Object.assign({}, solvedMap);
  subs.forEach(function(s) {
    var guesses = (s.payload && s.payload.guesses) || [];
    var prevLen = (hist[s.user_id] || []).length;
    if (guesses.length > prevLen) {
      needsSync = true;
      var evaluated = guesses.map(function(g) { return { guess: g, res: mlEval(code, g) }; });
      nextHist[s.user_id] = evaluated;
      var winIdx = evaluated.findIndex(function(x) { return x.res.exact === code.length; });
      if (winIdx >= 0 && !nextSolved[s.user_id]) {
        nextSolved[s.user_id] = { tries: winIdx + 1, score: Math.max(10, 110 - (winIdx + 1) * 10) };
      }
    }
  });
  if (needsSync && !_mlEvalBusy) {
    _mlEvalBusy = true;
    DSGame.setState({
      publicState: {
        slots: slotsN, history: nextHist, solved: nextSolved,
        showSecret: !!st.showSecret, showScoreboard: !!st.showScoreboard, revealedCode: st.revealedCode || null
      }
    }).finally(function(){ _mlEvalBusy = false; });
  }

  var secretPegsHtml = code.map(function(k) {
    var c = ML_MAP[k] || ML_COLORS[0];
    return '<span class="ml-hist-peg" title="' + c.label + '" style="background:' + c.hex + ';border-color:' + c.border + '"></span>';
  }).join('');

  var rows = ctx.players.map(function(p) {
    var h = hist[p.id] || [];
    var win = solvedMap[p.id];
    return {
      id: p.id, code: p.code, name: p.full_name,
      attempts: h.length,
      solved: !!win,
      score: win ? win.score : 0
    };
  }).sort(function(a, b) {
    if (b.score !== a.score) return b.score - a.score;
    return a.attempts - b.attempts;
  });

  var lbHtml = rows.map(function(r, idx) {
    return '<tr class="' + (r.solved ? 'table-success' : '') + '">' +
      '<td>' + (idx + 1) + '</td>' +
      '<td><b>' + DSGame.esc(r.code) + '</b> <span class="text-muted">' + DSGame.esc(r.name) + '</span></td>' +
      '<td>' + r.attempts + ' / 12</td>' +
      '<td class="fw-bold text-primary">' + r.score + '</td>' +
      '<td>' + (r.solved ? '<span class="badge bg-success">สำเร็จ</span>' : '<span class="badge bg-light text-dark border">กำลังทาย</span>') + '</td>' +
    '</tr>';
  }).join('');

  el.innerHTML = '<div class="card border-warning mb-3">' +
    '<div class="card-header bg-warning bg-opacity-25 fw-bold d-flex flex-wrap justify-content-between align-items-center gap-2">' +
      '<span><i class="bi bi-eye-slash-fill me-1 text-danger"></i>รหัสสีลับ (เฉพาะครู · ' + slotsN + ' ช่อง)</span>' +
      '<div class="d-flex flex-wrap gap-1">' +
        '<button type="button" id="btnMlToggleLb" class="btn btn-sm ' + (st.showScoreboard ? 'btn-success' : 'btn-outline-secondary') + '">' +
          '<i class="bi bi-' + (st.showScoreboard ? 'eye-fill' : 'eye-slash-fill') + ' me-1"></i>' + (st.showScoreboard ? 'แสดง Leaderboard' : 'ซ่อน Leaderboard') +
        '</button>' +
        (sess.status === 'playing' ? '<button type="button" id="btnMlFinish" class="btn btn-sm btn-danger"><i class="bi bi-stop-circle me-1"></i>เฉลย &amp; จบเกม</button>' : '<span class="badge bg-dark align-self-center">จบเกมแล้ว</span>') +
      '</div>' +
    '</div>' +
    '<div class="card-body py-2 d-flex align-items-center gap-2">' + secretPegsHtml + '</div>' +
  '</div>' +
  '<div class="card"><div class="card-header fw-bold small"><i class="bi bi-trophy-fill text-warning me-1"></i>ตารางอันดับ MasterLogic (สด)</div>' +
  '<div class="table-responsive"><table class="table table-sm table-hover mb-0 small">' +
    '<thead><tr><th>#</th><th>ผู้เล่น</th><th>รอบที่ทาย</th><th>คะแนน</th><th>ผล</th></tr></thead>' +
    '<tbody>' + lbHtml + '</tbody></table></div></div>';

  document.getElementById('btnMlToggleLb').onclick = async function() {
    await DSGame.setState({
      publicState: Object.assign({}, st, { showScoreboard: !st.showScoreboard })
    });
  };
  var btnFin = document.getElementById('btnMlFinish');
  if (btnFin) btnFin.onclick = async function() {
    await DSGame.setState({
      publicState: Object.assign({}, st, { showSecret: true, revealedCode: code, showScoreboard: true }),
      status: 'finished'
    });
  };
});
</script>"""

MASTERLOGIC_STUDENT_CODE = """<style>
  .ml-peg-btn{width:40px;height:40px;border-radius:50%;border:2px solid #475569;box-shadow:inset 0 2px 4px rgba(255,255,255,.45),0 2px 4px rgba(0,0,0,.15);cursor:pointer;transition:transform .12s}
  .ml-peg-btn:hover:not(:disabled){transform:scale(1.1)}
  .ml-guess-slot{width:44px;height:44px;border-radius:50%;border:2px dashed #94a3b8;display:inline-flex;align-items:center;justify-content:center;cursor:pointer;background:#f8fafc}
  .ml-guess-slot.active-slot{border:3px solid #1a73e8;box-shadow:0 0 0 3px rgba(26,115,232,.2)}
  .ml-hist-peg{width:30px;height:30px;border-radius:50%;display:inline-block;border:2px solid #64748b;box-shadow:inset 0 1px 3px rgba(255,255,255,.45)}
  .hint-dot{width:12px;height:12px;border-radius:50%;display:inline-block}
  .hint-dot.black{background:#111827;border:1px solid #000}
  .hint-dot.white{background:#ffffff;border:1.5px solid #475569}
  .hint-dot.empty{background:#e2e8f0;border:1px solid #cbd5e1}
</style>
<div id="mlStuApp" class="container-fluid py-2"></div>
<script>
var ML_COLORS = [
  { key:'red', label:'แดง', hex:'#e53935', text:'#ffffff', border:'#b71c1c' },
  { key:'blue', label:'น้ำเงิน', hex:'#1e88e5', text:'#ffffff', border:'#0d47a1' },
  { key:'yellow', label:'เหลือง', hex:'#fdd835', text:'#212529', border:'#f9a825' },
  { key:'green', label:'เขียว', hex:'#43a047', text:'#ffffff', border:'#1b5e20' },
  { key:'purple', label:'ม่วง', hex:'#8e24aa', text:'#ffffff', border:'#4a148c' },
  { key:'pink', label:'ชมพู', hex:'#f06292', text:'#ffffff', border:'#ad1457' },
  { key:'white', label:'ขาว', hex:'#ffffff', text:'#212529', border:'#90a4ae' },
  { key:'orange', label:'ส้ม', hex:'#fb8c00', text:'#ffffff', border:'#e65100' }
];
var ML_MAP = {}; ML_COLORS.forEach(function(c){ ML_MAP[c.key] = c; });
var _mlDraft = [], _mlActiveSlot = 0;

DSGame.onUpdate(function(ctx) {
  var el = document.getElementById('mlStuApp');
  var sess = ctx.session;
  var st = ctx.state || {};
  if (sess.status === 'waiting') {
    el.innerHTML = '<div class="alert alert-info py-2"><i class="bi bi-hourglass-split me-2"></i>รอครูผู้สอนตั้งรหัสสีลับและกดเริ่มเกม MasterLogic...</div>';
    return;
  }
  var slotsN = st.slots || 4;
  while (_mlDraft.length < slotsN) _mlDraft.push(null);
  if (_mlDraft.length > slotsN) _mlDraft = _mlDraft.slice(0, slotsN);
  if (_mlActiveSlot >= slotsN) _mlActiveSlot = 0;

  var myHist = (st.history && ctx.me && st.history[ctx.me.id]) || [];
  var mySubGuesses = (ctx.mySubmission && ctx.mySubmission.payload && ctx.mySubmission.payload.guesses) || [];
  var myWin = st.solved && ctx.me && st.solved[ctx.me.id];
  var pendingEval = mySubGuesses.length > myHist.length;

  var bannerHtml = '';
  if (myWin) {
    bannerHtml = '<div class="alert alert-success py-2 mb-3"><i class="bi bi-trophy-fill me-2"></i>ยินดีด้วย! ถอดรหัสสำเร็จใน ' + myWin.tries + ' รอบ ได้ <b>' + myWin.score + ' คะแนน</b></div>';
  } else if (sess.status === 'finished') {
    bannerHtml = '<div class="alert alert-secondary py-2 mb-3"><i class="bi bi-flag-fill me-2"></i>เกมจบลงแล้ว</div>';
  } else if (myHist.length >= 12) {
    bannerHtml = '<div class="alert alert-warning py-2 mb-3">ใช้ครบ 12 รอบแล้วยังถอดรหัสไม่สำเร็จ</div>';
  } else {
    bannerHtml = '<div class="alert alert-info py-2 mb-3"><i class="bi bi-hand-index-thumb-fill me-2"></i>เลือกสีหมุด ' + slotsN + ' ช่องแล้วกดส่งคำทาย (ดำ = ถูกสี+ถูกตำแหน่ง · ขาว = ถูกสีแต่ผิดตำแหน่ง)</div>';
  }

  var histHtml = myHist.map(function(item, i) {
    var pegs = item.guess.map(function(k) {
      var c = ML_MAP[k] || ML_COLORS[0];
      return '<span class="ml-hist-peg me-1" title="' + c.label + '" style="background:' + c.hex + ';border-color:' + c.border + '"></span>';
    }).join('');
    var dots = '';
    for (var b = 0; b < item.res.exact; b++) dots += '<span class="hint-dot black me-1" title="ถูกสี+ตำแหน่ง"></span>';
    for (var w = 0; w < item.res.partial; w++) dots += '<span class="hint-dot white me-1" title="ถูกสี"></span>';
    for (var e = item.res.exact + item.res.partial; e < slotsN; e++) dots += '<span class="hint-dot empty me-1"></span>';
    return '<div class="d-flex flex-wrap justify-content-between align-items-center p-2 border rounded mb-1 bg-white">' +
      '<div class="d-flex align-items-center gap-2"><span class="badge bg-secondary">#' + (i + 1) + '</span>' + pegs + '</div>' +
      '<div class="d-flex align-items-center gap-1">' + dots + '<span class="small text-muted ms-1">(' + item.res.exact + ' ดำ / ' + item.res.partial + ' ขาว)</span></div>' +
    '</div>';
  }).join('');
  if (pendingEval) {
    histHtml += '<div class="alert alert-warning py-1 px-2 small mb-0"><i class="bi bi-arrow-repeat me-1"></i>กำลังตรวจคำทายล่าสุด...</div>';
  }

  var canPlay = sess.status === 'playing' && !myWin && myHist.length < 12;
  var inputHtml = '';
  if (canPlay) {
    var slotHtml = _mlDraft.map(function(k, idx) {
      var c = k ? ML_MAP[k] : null;
      var stCss = c ? ('background:' + c.hex + ';border:2px solid ' + c.border + ';') : '';
      return '<div class="ml-guess-slot js-stu-slot ' + (idx === _mlActiveSlot ? 'active-slot' : '') + '" data-i="' + idx + '" style="' + stCss + '"></div>';
    }).join('');
    var pal = ML_COLORS.slice(0, slotsN === 4 ? 6 : 8);
    var palHtml = pal.map(function(c) {
      return '<button type="button" class="ml-peg-btn js-stu-pal" data-k="' + c.key + '" title="' + c.label + '" style="background:' + c.hex + ';border-color:' + c.border + '"></button>';
    }).join('');
    inputHtml = '<div class="p-3 rounded border bg-light mb-3">' +
      '<div class="fw-semibold small mb-2">เลือกสีหมุดลงในแต่ละช่อง (คลิกช่องเพื่อย้ายตำแหน่ง / คลิกสีด้านล่าง):</div>' +
      '<div class="d-flex flex-wrap align-items-center gap-2 mb-3">' + slotHtml + '</div>' +
      '<div class="d-flex flex-wrap align-items-center gap-2 mb-3">' + palHtml + '</div>' +
      '<div class="d-flex gap-2">' +
        '<button type="button" class="btn btn-primary fw-semibold" id="btnMlSend"><i class="bi bi-send-fill me-1"></i>ส่งคำทายรอบนี้</button>' +
        '<button type="button" class="btn btn-outline-secondary" id="btnMlClear">ล้างช่อง</button>' +
      '</div></div>';
  }

  var revHtml = '';
  if (st.showSecret && st.revealedCode) {
    var rPegs = st.revealedCode.map(function(k) {
      var c = ML_MAP[k] || ML_COLORS[0];
      return '<span class="ml-hist-peg" style="background:' + c.hex + ';border-color:' + c.border + '"></span>';
    }).join('');
    revHtml = '<div class="p-3 rounded border border-success bg-success-subtle mb-3">' +
      '<div class="fw-bold text-success mb-2"><i class="bi bi-unlock-fill me-1"></i>เฉลยรหัสสีลับ:</div>' +
      '<div class="d-flex gap-2">' + rPegs + '</div></div>';
  }

  var showLb = !!(st.showScoreboard || sess.status === 'finished');
  var lbSection = '';
  if (!showLb) {
    lbSection = '<div class="card"><div class="card-header fw-bold"><i class="bi bi-trophy-fill me-2 text-warning"></i>ตารางคะแนน (Leaderboard)</div>' +
      '<div class="card-body text-center text-muted small py-4"><i class="bi bi-eye-slash fs-4 d-block mb-1"></i>ครูตั้งค่าแสดงเฉพาะผลคะแนนของตนเอง (ซ่อน Scoreboard รวม)</div></div>';
  } else {
    var lbRows = ctx.players.map(function(p) {
      var h = (st.history && st.history[p.id]) || [];
      var w = st.solved && st.solved[p.id];
      return { id: p.id, code: p.code, name: p.full_name, attempts: h.length, solved: !!w, score: w ? w.score : 0 };
    }).sort(function(a, b) { return b.score - a.score || a.attempts - b.attempts; });
    var lbTrs = lbRows.map(function(r, idx) {
      var isMe = ctx.me && String(r.id) === String(ctx.me.id);
      return '<tr class="' + (isMe ? 'table-primary fw-semibold' : '') + '">' +
        '<td>' + (idx + 1) + '</td><td>' + DSGame.esc(r.code) + '</td><td>' + r.attempts + '</td>' +
        '<td class="fw-bold text-primary">' + r.score + '</td>' +
        '<td>' + (r.solved ? '<span class="badge bg-success">สำเร็จ</span>' : '-') + '</td></tr>';
    }).join('');
    lbSection = '<div class="card"><div class="card-header fw-bold"><i class="bi bi-trophy-fill me-2 text-warning"></i>ตารางคะแนน (Leaderboard)</div>' +
      '<div class="table-responsive"><table class="table table-sm table-hover mb-0 small">' +
      '<thead><tr><th>#</th><th>รหัส</th><th>รอบ</th><th>คะแนน</th><th>ผล</th></tr></thead><tbody>' + lbTrs + '</tbody></table></div></div>';
  }

  el.innerHTML = '<div class="row g-3">' +
    '<div class="col-lg-7">' +
      '<div class="card mb-2"><div class="card-header d-flex justify-content-between align-items-center">' +
        '<div><span class="fw-bold">MasterLogic</span> <span class="badge bg-info text-dark">' + slotsN + ' ช่อง</span></div>' +
        '<span class="badge bg-primary">' + myHist.length + ' / 12</span>' +
      '</div><div class="card-body">' + bannerHtml + '<div class="mb-3">' + (histHtml || '<div class="text-muted small text-center py-2">ยังไม่มีประวัติการทาย</div>') + '</div>' + inputHtml + revHtml + '</div></div>' +
    '</div>' +
    '<div class="col-lg-5">' + lbSection + '</div>' +
  '</div>';

  function refreshDraftDom() {
    el.querySelectorAll('.js-stu-slot').forEach(function(sb, idx) {
      sb.classList.toggle('active-slot', idx === _mlActiveSlot);
      var k = _mlDraft[idx];
      if (k && ML_MAP[k]) {
        sb.style.background = ML_MAP[k].hex;
        sb.style.border = '2px solid ' + ML_MAP[k].border;
      } else {
        sb.style.background = '#f8fafc';
        sb.style.border = idx === _mlActiveSlot ? '3px solid #1a73e8' : '2px dashed #94a3b8';
      }
    });
  }
  el.querySelectorAll('.js-stu-slot').forEach(function(b) {
    b.onclick = function() { _mlActiveSlot = parseInt(b.getAttribute('data-i'), 10); refreshDraftDom(); };
  });
  el.querySelectorAll('.js-stu-pal').forEach(function(b) {
    b.onclick = function() {
      _mlDraft[_mlActiveSlot] = b.getAttribute('data-k');
      _mlActiveSlot = (_mlActiveSlot + 1) % slotsN;
      refreshDraftDom();
    };
  });
  var btnClr = document.getElementById('btnMlClear');
  if (btnClr) btnClr.onclick = function() {
    _mlDraft = Array(slotsN).fill(null);
    _mlActiveSlot = 0;
    refreshDraftDom();
  };
  var btnSend = document.getElementById('btnMlSend');
  if (btnSend) btnSend.onclick = async function() {
    if (_mlDraft.some(function(x){ return !x; })) return alert('กรุณาเลือกสีให้ครบทั้ง ' + slotsN + ' ช่อง');
    var nextG = mySubGuesses.concat([_mlDraft.slice()]);
    _mlDraft = Array(slotsN).fill(null);
    _mlActiveSlot = 0;
    await DSGame.submit({ guesses: nextG }, 1);
  };
});
</script>"""

POSITIONX_STAFF_CODE = """<style>
  .px-row-track{display:flex;flex-wrap:nowrap;align-items:center;width:100%;overflow-x:auto;padding:6px 4px;gap:8px}
  .px-card{position:relative;flex-shrink:0;width:54px;height:74px;border-radius:9px;background:#fff;border:2px solid #475569;color:#0f172a;display:inline-flex;align-items:center;justify-content:center;font-weight:800;font-size:1.15rem;box-shadow:-2px 2px 6px rgba(15,23,42,.14);user-select:none}
  .px-corner-num{position:absolute;top:3px;left:5px;font-size:.68rem;font-weight:800;line-height:1;color:#334155}
  .px-slot-empty{flex-shrink:0;width:54px;height:74px;border-radius:9px;border:2px dashed #cbd5e1;background:rgba(255,255,255,.85);display:inline-flex;align-items:center;justify-content:center;font-size:.74rem;color:#94a3b8}
  .px-slot-x{border-color:#ef4444;background:#fef2f2;color:#dc2626;font-weight:800}
</style>
<div id="pxStaffApp" class="container-fluid py-2"></div>
<script>
var _pxPosX = 6;
function pxRenderRows(rows, posX) {
  return (rows || []).map(function(r, rIdx) {
    var html = '';
    for (var i = 0; i < posX; i++) {
      if (i < r.length) {
        html += '<div class="px-card"><span class="px-corner-num">' + r[i] + '</span>' + r[i] + '</div>';
      } else if (i === posX - 1) {
        html += '<div class="px-slot-empty px-slot-x">X (' + posX + ')</div>';
      } else {
        html += '<div class="px-slot-empty">' + (i + 1) + '</div>';
      }
    }
    return '<div class="border rounded p-2 mb-2 bg-light"><div class="small fw-bold text-muted mb-1">แถวที่ ' + (rIdx + 1) + ' (ต่อท้ายมากกว่า ' + r[r.length - 1] + ')</div><div class="px-row-track">' + html + '</div></div>';
  }).join('');
}

DSGame.onUpdate(function(ctx) {
  var el = document.getElementById('pxStaffApp');
  var sess = ctx.session;
  var st = ctx.state || {};
  var sec = ctx.secret || {};
  if (sess.status === 'waiting') {
    el.innerHTML = '<div class="card border-info shadow-sm">' +
      '<div class="card-header bg-info bg-opacity-10 fw-bold d-flex justify-content-between align-items-center">' +
        '<span><i class="bi bi-layers-fill text-info me-1"></i>Position X — ตั้งค่าและแจกการ์ด</span>' +
        '<span class="badge bg-primary">Login พร้อมเล่น ' + (sess.logged_in_ready_count || 0) + ' คน</span>' +
      '</div>' +
      '<div class="card-body d-flex flex-wrap gap-3 align-items-center">' +
        '<div class="d-flex align-items-center gap-2"><span class="small fw-bold">ตำแหน่งที่ X (ต้องเก็บการ์ด):</span>' +
          '<button type="button" class="btn btn-sm js-px-x ' + (_pxPosX===5?'btn-info text-dark fw-bold':'btn-outline-secondary') + '" data-x="5">X = 5</button>' +
          '<button type="button" class="btn btn-sm js-px-x ' + (_pxPosX===6?'btn-info text-dark fw-bold':'btn-outline-secondary') + '" data-x="6">X = 6</button>' +
          '<button type="button" class="btn btn-sm js-px-x ' + (_pxPosX===7?'btn-info text-dark fw-bold':'btn-outline-secondary') + '" data-x="7">X = 7</button>' +
        '</div>' +
        '<button class="btn btn-primary fw-bold ms-auto" id="btnPxStart"><i class="bi bi-play-fill me-1"></i>แจกการ์ดคนละ 10 ใบ &amp; เริ่มเกม</button>' +
      '</div></div>';
    el.querySelectorAll('.js-px-x').forEach(function(b) {
      b.onclick = function() {
        _pxPosX = parseInt(b.getAttribute('data-x'), 10);
        el.querySelectorAll('.js-px-x').forEach(function(x){
          var on = parseInt(x.getAttribute('data-x'),10) === _pxPosX;
          x.className = 'btn btn-sm js-px-x ' + (on?'btn-info text-dark fw-bold':'btn-outline-secondary');
        });
      };
    });
    document.getElementById('btnPxStart').onclick = async function() {
      var res = await DSGame.startSession();
      var players = res.players || [];
      var deck = [];
      var total = Math.max(104, players.length * 10 + 4);
      for (var n = 1; n <= total; n++) deck.push(n);
      for (var i = deck.length - 1; i > 0; i--) { var j = Math.floor(Math.random() * (i + 1)); var t = deck[i]; deck[i] = deck[j]; deck[j] = t; }
      var rows = deck.slice(0, 4).sort(function(a, b) { return a - b; }).map(function(c) { return [c]; });
      var hands = {}, scores = {}, idx = 4;
      players.forEach(function(p) {
        hands[p.id] = deck.slice(idx, idx + 10).sort(function(a, b) { return a - b; });
        scores[p.id] = 0;
        idx += 10;
      });
      await DSGame.setState({
        publicState: { rows: rows, scores: scores, positionX: _pxPosX, handsPreview: hands, lastLog: [] },
        secretState: { hands: hands },
        currentRound: 1
      });
    };
    return;
  }

  var posX = st.positionX || 6;
  var scores = st.scores || {};
  var lbRows = ctx.players.map(function(p) { return { id: p.id, code: p.code, name: p.full_name, score: scores[p.id] || 0 }; })
    .sort(function(a, b) { return a.score - b.score; });
  var lbHtml = lbRows.map(function(r, idx) {
    return '<tr><td>' + (idx + 1) + '</td><td><b>' + DSGame.esc(r.code) + '</b> <span class="text-muted">' + DSGame.esc(r.name) + '</span></td>' +
      '<td class="fw-bold text-danger text-end">' + r.score + '</td></tr>';
  }).join('');
  var logHtml = (st.lastLog || []).map(function(line) { return '<li>' + DSGame.esc(line) + '</li>'; }).join('');

  el.innerHTML = '<div class="d-flex flex-wrap gap-2 align-items-center mb-3">' +
    '<span class="badge bg-primary fs-6">รอบที่ ' + sess.current_round + ' / 10</span>' +
    '<span class="badge bg-danger">X = ' + posX + '</span>' +
    '<span class="badge bg-secondary">ส่งการ์ดแล้ว ' + ctx.submittedCount + ' / ' + ctx.players.length + ' คน</span>' +
    (sess.status === 'playing' ? '<button class="btn btn-danger btn-sm ms-auto fw-bold" id="btnPxResolve"><i class="bi bi-lightning-fill me-1"></i>ประมวลผลรอบนี้</button>' : '<span class="badge bg-dark ms-auto fs-6">จบเกมแล้ว</span>') +
  '</div>' +
  '<div class="row g-3">' +
    '<div class="col-lg-8">' + pxRenderRows(st.rows, posX) +
      (logHtml ? '<div class="card mt-2"><div class="card-header py-1 fw-bold small">ผลรอบล่าสุด</div><ul class="mb-0 py-2 small">' + logHtml + '</ul></div>' : '') +
    '</div>' +
    '<div class="col-lg-4">' +
      '<div class="card"><div class="card-header fw-bold small"><i class="bi bi-trophy-fill text-warning me-1"></i>อันดับคะแนนโทษ (น้อยสุดชนะ)</div>' +
      '<div class="table-responsive"><table class="table table-sm table-hover mb-0 small"><thead><tr><th>#</th><th>ผู้เล่น</th><th class="text-end">โทษ</th></tr></thead><tbody>' + lbHtml + '</tbody></table></div></div>' +
    '</div>' +
  '</div>';

  var btnRes = document.getElementById('btnPxResolve');
  if (btnRes) btnRes.onclick = async function() {
    var subs = await DSGame.getSubmissions(sess.current_round);
    var hands = JSON.parse(JSON.stringify(sec.hands || st.handsPreview || {}));
    var rowsState = (st.rows || []).map(function(r) { return r.slice(); });
    var nextScores = Object.assign({}, scores);
    var picks = [];
    ctx.players.forEach(function(p) {
      var h = (hands[p.id] || []).slice();
      if (!h.length) return;
      var sub = subs.find(function(s) { return String(s.user_id) === String(p.id); });
      var card = sub && sub.payload && h.indexOf(Number(sub.payload.card)) >= 0 ? Number(sub.payload.card) : h[Math.floor(Math.random() * h.length)];
      hands[p.id] = h.filter(function(x) { return x !== card; });
      picks.push({ pid: p.id, code: p.code, card: card });
    });
    picks.sort(function(a, b) { return a.card - b.card; });
    var logs = [];
    picks.forEach(function(pk) {
      var bestIdx = -1, bestTail = -1;
      rowsState.forEach(function(r, i) {
        var t = r[r.length - 1];
        if (t < pk.card && t > bestTail) { bestTail = t; bestIdx = i; }
      });
      if (bestIdx === -1) {
        var minIdx = 0;
        rowsState.forEach(function(r, i) { if (r.length < rowsState[minIdx].length) minIdx = i; });
        var pen = rowsState[minIdx].length;
        nextScores[pk.pid] = (nextScores[pk.pid] || 0) + pen;
        logs.push(pk.code + ' ลงใบ ' + pk.card + ' ต่ำกว่าทุกแถว -> เก็บแถว ' + (minIdx + 1) + ' (+' + pen + ' โทษ)');
        rowsState[minIdx] = [pk.card];
      } else if (rowsState[bestIdx].length >= posX - 1) {
        var penX = rowsState[bestIdx].length;
        nextScores[pk.pid] = (nextScores[pk.pid] || 0) + penX;
        logs.push(pk.code + ' ลงใบ ' + pk.card + ' ชนตำแหน่ง X แถว ' + (bestIdx + 1) + ' -> เก็บ +' + penX + ' โทษ');
        rowsState[bestIdx] = [pk.card];
      } else {
        rowsState[bestIdx].push(pk.card);
        logs.push(pk.code + ' ลงใบ ' + pk.card + ' ต่อท้ายแถว ' + (bestIdx + 1));
      }
    });
    var nextRound = sess.current_round + 1;
    var done = nextRound > 10;
    await DSGame.setState({
      publicState: { rows: rowsState, scores: nextScores, positionX: posX, handsPreview: hands, lastLog: logs },
      secretState: { hands: hands },
      currentRound: done ? sess.current_round : nextRound,
      status: done ? 'finished' : 'playing'
    });
  };
});
</script>"""

POSITIONX_STUDENT_CODE = """<style>
  .px-row-track{display:flex;flex-wrap:nowrap;align-items:center;width:100%;overflow-x:auto;padding:6px 4px;gap:8px}
  .px-card{position:relative;flex-shrink:0;width:54px;height:74px;border-radius:9px;background:#fff;border:2px solid #475569;color:#0f172a;display:inline-flex;align-items:center;justify-content:center;font-weight:800;font-size:1.15rem;box-shadow:-2px 2px 6px rgba(15,23,42,.14);user-select:none;transition:transform .14s ease}
  .px-corner-num{position:absolute;top:3px;left:5px;font-size:.68rem;font-weight:800;line-height:1;color:#334155}
  .px-hand-card{cursor:pointer;transition:transform .12s,border-color .12s,box-shadow .12s}
  .px-hand-card:hover{transform:translateY(-4px);border-color:#1a73e8}
  .px-hand-card.selected{border:3px solid #1a73e8;background:#eff6ff;color:#0d47a1;transform:translateY(-6px);box-shadow:0 6px 14px rgba(26,115,232,.25)}
  .px-slot-empty{flex-shrink:0;width:54px;height:74px;border-radius:9px;border:2px dashed #cbd5e1;background:rgba(255,255,255,.85);display:inline-flex;align-items:center;justify-content:center;font-size:.74rem;color:#94a3b8}
  .px-slot-x{border-color:#ef4444;background:#fef2f2;color:#dc2626;font-weight:800}
</style>
<div id="pxStuApp" class="container-fluid py-2"></div>
<script>
var _pxPicked = null;
function pxStuRowsHtml(rows, posX) {
  return (rows || []).map(function(r, rIdx) {
    var html = '';
    for (var i = 0; i < posX; i++) {
      if (i < r.length) {
        html += '<div class="px-card"><span class="px-corner-num">' + r[i] + '</span>' + r[i] + '</div>';
      } else if (i === posX - 1) {
        html += '<div class="px-slot-empty px-slot-x">X (' + posX + ')</div>';
      } else {
        html += '<div class="px-slot-empty">' + (i + 1) + '</div>';
      }
    }
    return '<div class="border rounded p-2 mb-2 bg-light"><div class="small fw-bold text-muted mb-1">แถวที่ ' + (rIdx + 1) + '</div><div class="px-row-track">' + html + '</div></div>';
  }).join('');
}

DSGame.onUpdate(function(ctx) {
  var el = document.getElementById('pxStuApp');
  var sess = ctx.session;
  var st = ctx.state || {};
  if (sess.status === 'waiting') {
    el.innerHTML = '<div class="alert alert-info py-2"><i class="bi bi-hourglass-split me-2"></i>รอครูแจกการ์ดและเริ่มเกม Position X...</div>';
    return;
  }
  if (ctx.me && ctx.me.waiting_next_game) {
    el.innerHTML = '<div class="alert alert-warning py-2">เกมนี้เริ่มไปแล้ว กรุณารอเกมรอบถัดไป</div>';
    return;
  }
  var posX = st.positionX || 6;
  var myScore = (st.scores && ctx.me && st.scores[ctx.me.id]) || 0;
  var mySub = ctx.mySubmission && ctx.mySubmission.payload ? Number(ctx.mySubmission.payload.card) : null;
  var hand = (st.handsPreview && ctx.me && st.handsPreview[ctx.me.id]) || [];
  if (mySub !== null) _pxPicked = mySub;
  if (_pxPicked !== null && hand.indexOf(_pxPicked) < 0) _pxPicked = null;

  var banner = sess.status === 'finished'
    ? '<div class="alert alert-secondary py-2 mb-3"><i class="bi bi-flag-fill me-2"></i>เกมจบแล้ว! คะแนนโทษรวมของคุณคือ <b>' + myScore + '</b> คะแนน</div>'
    : (mySub !== null
      ? '<div class="alert alert-success py-2 mb-3"><i class="bi bi-check-circle-fill me-2"></i>เลือกการ์ดหมายเลข <b>' + mySub + '</b> แล้ว — รอครูประมวลผลรอบนี้</div>'
      : '<div class="alert alert-info py-2 mb-3"><i class="bi bi-hand-index-thumb-fill me-2"></i>คลิกเลือกการ์ดในมือ 1 ใบ แล้วกดยืนยันเลือกการ์ด (ระวังตกตำแหน่ง X)</div>');

  var cardsHtml = hand.map(function(c) {
    var sel = _pxPicked === c ? 'selected' : '';
    return '<div class="px-card px-hand-card ' + sel + ' js-px-hand" data-c="' + c + '"><span class="px-corner-num">' + c + '</span>' + c + '</div>';
  }).join('');

  var lbRows = ctx.players.map(function(p) {
    return { id: p.id, code: p.code, score: (st.scores && st.scores[p.id]) || 0 };
  }).sort(function(a, b) { return a.score - b.score; });
  var lbTrs = lbRows.map(function(r, idx) {
    var isMe = ctx.me && String(r.id) === String(ctx.me.id);
    return '<tr class="' + (isMe ? 'table-primary fw-semibold' : '') + '"><td>' + (idx + 1) + '</td><td>' + DSGame.esc(r.code) + '</td><td class="text-end fw-bold text-danger">' + r.score + '</td></tr>';
  }).join('');

  var logHtml = (st.lastLog || []).map(function(l) { return '<li>' + DSGame.esc(l) + '</li>'; }).join('');

  el.innerHTML = banner + '<div class="row g-3">' +
    '<div class="col-lg-8">' +
      '<div class="card mb-3"><div class="card-header d-flex justify-content-between align-items-center">' +
        '<span class="fw-bold">กระดาน 4 แถว (X = ' + posX + ')</span>' +
        '<div class="d-flex gap-2"><span class="badge bg-primary">รอบที่ ' + sess.current_round + '/10</span><span class="badge bg-danger">คะแนนโทษของฉัน: ' + myScore + '</span></div>' +
      '</div><div class="card-body">' + pxStuRowsHtml(st.rows, posX) + '</div></div>' +
      (sess.status === 'playing' ? '<div class="card mb-3"><div class="card-header fw-bold"><i class="bi bi-hand-index-thumb me-2 text-primary"></i>การ์ดในมือของคุณ (' + hand.length + ' ใบ)</div>' +
        '<div class="card-body"><div class="d-flex flex-wrap gap-2 mb-3">' + cardsHtml + '</div>' +
        '<button type="button" class="btn btn-primary fw-semibold ' + (_pxPicked ? '' : 'd-none') + '" id="btnConfirmPx"><i class="bi bi-check2-circle me-1"></i>ยืนยันเลือกการ์ดใบนี้ (' + (_pxPicked || '') + ')</button>' +
      '</div></div>' : '') +
      (logHtml ? '<div class="card"><div class="card-header fw-bold small">ผลรอบล่าสุด</div><ul class="mb-0 py-2 small">' + logHtml + '</ul></div>' : '') +
    '</div>' +
    '<div class="col-lg-4">' +
      '<div class="card"><div class="card-header fw-bold"><i class="bi bi-trophy-fill me-2 text-warning"></i>อันดับ (มากสุดแพ้)</div>' +
      '<div class="table-responsive"><table class="table table-sm table-hover mb-0 small"><thead><tr><th>#</th><th>ผู้เล่น</th><th class="text-end">โทษ</th></tr></thead><tbody>' + lbTrs + '</tbody></table></div></div>' +
    '</div>' +
  '</div>';

  el.querySelectorAll('.js-px-hand').forEach(function(cardEl) {
    cardEl.onclick = function() {
      _pxPicked = parseInt(cardEl.getAttribute('data-c'), 10);
      el.querySelectorAll('.js-px-hand').forEach(function(x){ x.classList.toggle('selected', parseInt(x.getAttribute('data-c'),10) === _pxPicked); });
      var btn = document.getElementById('btnConfirmPx');
      if (btn) { btn.classList.remove('d-none'); btn.innerHTML = '<i class="bi bi-check2-circle me-1"></i>ยืนยันเลือกการ์ดใบนี้ (' + _pxPicked + ')'; }
    };
  });
  var btnConfirm = document.getElementById('btnConfirmPx');
  if (btnConfirm) btnConfirm.onclick = async function() {
    if (_pxPicked) await DSGame.submit({ card: _pxPicked });
  };
});
</script>"""

TROPHYLINE_STAFF_CODE = """<style>
  .tl-round-card{border:1.5px solid #cbd5e1;border-radius:14px;background:#fff;overflow:hidden}
  .tl-line-stage{position:relative;padding:36px 24px 48px;overflow-x:auto;background:#fafafa}
  .tl-track{position:relative;display:flex;align-items:center;justify-content:space-between;min-width:100%;height:16px}
  .tl-track.single-pin{justify-content:center}
  .tl-black-line{position:absolute;left:0;right:0;top:50%;height:4px;transform:translateY(-50%);background:#111827;border-radius:999px;z-index:1}
  .tl-pin-slot{position:relative;z-index:2;display:flex;flex-direction:column;align-items:center;min-width:34px;flex-shrink:0}
  .tl-trophy-badge{position:absolute;top:-30px;font-size:1.1rem;color:#eab308;filter:drop-shadow(0 2px 3px rgba(0,0,0,.22))}
  .tl-pin-icon{font-size:1.02rem;line-height:1;display:inline-block;color:#38bdf8;transform:translateY(-4px)}
  .tl-dot-on-line{width:6px;height:6px;border-radius:50%;background:#38bdf8;border:1.5px solid #fff;box-shadow:0 0 0 1px #111827;margin-top:-3px}
  .tl-pin-slot.is-trophy .tl-dot-on-line{width:9px;height:9px}
  .tl-pin-reveal{position:absolute;top:20px;text-align:center;white-space:nowrap;line-height:1.15}
  .tl-pin-num{display:inline-block;font-weight:700;font-size:.78rem;padding:1px 3px;color:#111827}
  .tl-pin-slot.is-trophy .tl-pin-num{color:#fff;padding:1px 6px;border-radius:6px;font-weight:800}
  .tl-pin-owner{font-size:.68rem;font-weight:700;border-radius:4px;padding:0 4px;margin-top:2px}
  .tl-pin-slot.tl-trophy-r1 .tl-trophy-badge{color:#9a2a14}.tl-pin-slot.tl-trophy-r1 .tl-dot-on-line{background:#9a2a14}.tl-pin-slot.tl-trophy-r1 .tl-pin-num{background:#882210}.tl-pin-slot.tl-trophy-r1 .tl-pin-owner{color:#7f1d1d;background:#fee2e2}
  .tl-pin-slot.tl-trophy-r2 .tl-trophy-badge{color:#94a3b8}.tl-pin-slot.tl-trophy-r2 .tl-dot-on-line{background:#94a3b8}.tl-pin-slot.tl-trophy-r2 .tl-pin-num{background:#475569}.tl-pin-slot.tl-trophy-r2 .tl-pin-owner{color:#1e293b;background:#e2e8f0}
  .tl-pin-slot.tl-trophy-r3 .tl-trophy-badge{color:#eab308}.tl-pin-slot.tl-trophy-r3 .tl-dot-on-line{background:#eab308}.tl-pin-slot.tl-trophy-r3 .tl-pin-num{background:#ca8a04}.tl-pin-slot.tl-trophy-r3 .tl-pin-owner{color:#92400e;background:#fef3c7}
  .tl-countdown-sec{font-variant-numeric:tabular-nums;font-weight:800;font-size:1.1rem}
  @keyframes tlPulse{0%,100%{box-shadow:0 0 0 0 rgba(220,38,38,.35)}50%{box-shadow:0 0 0 6px rgba(220,38,38,0)}}
  .tl-countdown-urgent{animation:tlPulse .9s infinite}
</style>
<div id="tlStaffApp" class="container-fluid py-2"></div>
<script>
function tlRenderRoundCard(r) {
  var rCls = r.round === 1 ? 'tl-trophy-r1' : (r.round === 2 ? 'tl-trophy-r2' : 'tl-trophy-r3');
  var rLabel = r.round === 1 ? 'รอบ 1 · ทองแดง (+2)' : (r.round === 2 ? 'รอบ 2 · เงิน (+4)' : 'รอบ 3 · ทอง (+5)');
  var pinsHtml = r.pins.length ? r.pins.map(function(p) {
    var cls = p.hasTrophy ? ('is-trophy ' + rCls) : '';
    var badge = p.hasTrophy ? '<span class="tl-trophy-badge"><i class="bi bi-trophy-fill"></i></span>' : '';
    var pinIc = p.isCenter ? '<span class="tl-pin-icon" style="color:#dc2626;" title="หมุดกึ่งกลาง"><i class="bi bi-geo-alt-fill"></i></span>' : '<span class="tl-pin-icon"><i class="bi bi-pin-fill"></i></span>';
    return '<div class="tl-pin-slot ' + cls + '">' + badge + pinIc + '<span class="tl-dot-on-line"></span>' +
      '<div class="tl-pin-reveal"><span class="tl-pin-num">' + p.num + '</span>' +
      (p.hasTrophy ? '<div class="tl-pin-owner">' + DSGame.esc(p.code) + '</div>' : '') + '</div></div>';
  }).join('') : '<div class="text-center text-muted small w-100">ไม่มีตัวเลขไม่ซ้ำที่รอดในรอบนี้</div>';
  return '<div class="tl-round-card mb-3"><div class="px-3 py-2 bg-light border-bottom d-flex justify-content-between align-items-center small fw-bold">' +
    '<span>' + rLabel + '</span><span class="text-muted">หมุดบนเส้น ' + r.pins.length + ' ตัว · ถ้วยรางวัล ' + r.pins.filter(function(p){return p.hasTrophy;}).length + ' ใบ</span></div>' +
    '<div class="tl-line-stage"><div class="tl-track ' + (r.pins.length <= 1 ? 'single-pin' : '') + '"><div class="tl-black-line"></div>' + pinsHtml + '</div></div></div>';
}

DSGame.onUpdate(function(ctx) {
  var el = document.getElementById('tlStaffApp');
  var sess = ctx.session;
  var st = ctx.state || {};
  if (sess.status === 'waiting') {
    el.innerHTML = '<div class="alert alert-info d-flex flex-wrap justify-content-between align-items-center gap-2">' +
      '<div><strong><i class="bi bi-trophy-fill text-warning me-1"></i>Trophy Line (1–80 · เล่น 3 รอบ)</strong> — พร้อมเล่น <b>' + (sess.logged_in_ready_count || 0) + '</b> คน</div>' +
      '<button class="btn btn-primary fw-bold" id="btnTlStart"><i class="bi bi-play-fill me-1"></i>เปิดรับตัวเลกรอบที่ 1</button></div>';
    document.getElementById('btnTlStart').onclick = async function() {
      await DSGame.startSession();
      await DSGame.setState({ publicState: { phase: 'open', rounds: [], removed: [], scores: {} }, currentRound: 1 });
    };
    return;
  }

  var phase = st.phase || 'open';
  var rounds = st.rounds || [];
  var scores = st.scores || {};
  var cdHtml = '';
  if (sess.countdown_active) {
    var sec = Math.max(0, Math.ceil((sess.countdown_remaining_ms || 0) / 1000));
    cdHtml = '<div class="alert ' + (sec <= 10 ? 'alert-danger tl-countdown-urgent' : 'alert-warning') + ' py-2 d-flex justify-content-between align-items-center mb-2">' +
      '<span><i class="bi bi-stopwatch-fill me-1"></i>นับถอยหลัง <span class="tl-countdown-sec">' + sec + '</span> วินาที — หมดเวลาปิดรอบอัตโนมัติ</span>' +
      '<button type="button" class="btn btn-sm btn-outline-dark" id="btnTlCancelCd">ยกเลิกจับเวลา</button></div>';
  }

  var controls = '<div class="d-flex flex-wrap gap-2 align-items-center mb-2">' +
    '<span class="badge bg-primary fs-6">รอบที่ ' + sess.current_round + ' / 3</span>' +
    '<span class="badge bg-secondary">ส่งแล้ว ' + ctx.submittedCount + ' / ' + ctx.players.length + ' คน</span>' +
    (phase === 'open' && sess.status === 'playing'
      ? '<div class="ms-auto d-flex flex-wrap gap-2">' +
          (!sess.countdown_active ? '<button class="btn btn-warning btn-sm fw-semibold text-dark" id="btnTlCd"><i class="bi bi-stopwatch me-1"></i>จับเวลา 30 วิ</button>' : '') +
          '<button class="btn btn-danger btn-sm fw-bold" id="btnTlClose"><i class="bi bi-lock-fill me-1"></i>ปิดรอบ &amp; เฉลยเส้นถ้วยรางวัล</button>' +
        '</div>'
      : (sess.current_round < 3 ? '<button class="btn btn-success btn-sm ms-auto fw-bold" id="btnTlNext"><i class="bi bi-play-fill me-1"></i>เปิดรอบที่ ' + (sess.current_round + 1) + '</button>' : '<span class="badge bg-dark ms-auto fs-6">ครบ 3 รอบแล้ว</span>')) +
  '</div>';

  var linesHtml = rounds.slice().reverse().map(tlRenderRoundCard).join('');
  var remHtml = (st.removed && st.removed.length) ? '<div class="small text-muted mb-2">ตัวเลขที่หลุดเส้น (ห้ามใช้ซ้ำ): ' + st.removed.slice().sort(function(a,b){return a-b;}).join(', ') + '</div>' : '';

  el.innerHTML = controls + cdHtml + linesHtml + remHtml + '<div id="tlLb"></div>';

  var lbRows = Object.keys(scores).filter(function(uid) { return scores[uid] > 0; }).map(function(uid) {
    var p = ctx.players.find(function(x) { return String(x.id) === String(uid); }) || { code: uid, full_name: '' };
    return { code: p.code, name: p.full_name, score: scores[uid] };
  });
  DSGame.renderTop20(document.getElementById('tlLb'), lbRows);

  var btnCd = document.getElementById('btnTlCd');
  if (btnCd) btnCd.onclick = function() { DSGame.startCountdown(30); };
  var btnCCd = document.getElementById('btnTlCancelCd');
  if (btnCCd) btnCCd.onclick = function() { DSGame.cancelCountdown(); };

  var btnClose = document.getElementById('btnTlClose');
  if (btnClose) btnClose.onclick = async function() {
    await DSGame.cancelCountdown();
    var subs = await DSGame.getSubmissions(sess.current_round);
    var picks = [];
    subs.forEach(function(s) {
      if (s.payload) {
        if (s.payload.n1) picks.push({ uid: s.user_id, code: s.code, num: Number(s.payload.n1) });
        if (s.payload.n2) picks.push({ uid: s.user_id, code: s.code, num: Number(s.payload.n2) });
      }
    });
    var freq = {};
    picks.forEach(function(p) { freq[p.num] = (freq[p.num] || 0) + 1; });
    var removedSet = {};
    (st.removed || []).forEach(function(n) { removedSet[n] = true; });
    var surv = picks.filter(function(p) { return freq[p.num] === 1 && !removedSet[p.num]; }).sort(function(a, b) { return a.num - b.num; });
    var n = surv.length, cSet = {}, tSet = {};
    if (n >= 3) {
      var mid = n % 2 === 1 ? [Math.floor(n / 2)] : [n / 2 - 1, n / 2];
      mid.forEach(function(i) { cSet[i] = true; });
      for (var i = mid[0] - 1; i >= 0; i -= 2) tSet[i] = true;
      for (var j = mid[mid.length - 1] + 1; j < n; j += 2) tSet[j] = true;
    }
    var rPts = { 1: 2, 2: 4, 3: 5 }[sess.current_round] || 2;
    var pins = surv.map(function(p, idx) {
      var isT = !!tSet[idx], isC = !!cSet[idx];
      if (!isT && !isC) removedSet[p.num] = true;
      return { uid: p.uid, code: p.code, num: p.num, hasTrophy: isT, isCenter: isC };
    });
    var nextScores = Object.assign({}, scores);
    var winCnt = {};
    pins.filter(function(p) { return p.hasTrophy; }).forEach(function(p) { winCnt[p.uid] = (winCnt[p.uid] || 0) + 1; });
    Object.keys(winCnt).forEach(function(uid) {
      var c = winCnt[uid];
      nextScores[uid] = (nextScores[uid] || 0) + (c >= 2 ? c * rPts * 2 : c * rPts);
    });
    var nextRounds = rounds.concat([{ round: sess.current_round, pins: pins }]);
    await DSGame.setState({
      publicState: { phase: 'closed', rounds: nextRounds, removed: Object.keys(removedSet).map(Number), scores: nextScores },
      status: sess.current_round >= 3 ? 'finished' : 'playing'
    });
  };
  var btnNext = document.getElementById('btnTlNext');
  if (btnNext) btnNext.onclick = async function() {
    await DSGame.setState({ publicState: Object.assign({}, st, { phase: 'open' }), currentRound: sess.current_round + 1 });
  };
});
</script>"""

TROPHYLINE_STUDENT_CODE = """<style>
  .tl-round-card{border:1.5px solid #cbd5e1;border-radius:14px;background:#fff;overflow:hidden}
  .tl-line-stage{position:relative;padding:36px 24px 48px;overflow-x:auto;background:#fafafa}
  .tl-track{position:relative;display:flex;align-items:center;justify-content:space-between;min-width:100%;height:16px}
  .tl-track.single-pin{justify-content:center}
  .tl-black-line{position:absolute;left:0;right:0;top:50%;height:4px;transform:translateY(-50%);background:#111827;border-radius:999px;z-index:1}
  .tl-pin-slot{position:relative;z-index:2;display:flex;flex-direction:column;align-items:center;min-width:34px;flex-shrink:0}
  .tl-trophy-badge{position:absolute;top:-30px;font-size:1.1rem;color:#eab308}
  .tl-pin-icon{font-size:1.02rem;line-height:1;display:inline-block;color:#38bdf8;transform:translateY(-4px)}
  .tl-dot-on-line{width:6px;height:6px;border-radius:50%;background:#38bdf8;border:1.5px solid #fff;box-shadow:0 0 0 1px #111827;margin-top:-3px}
  .tl-pin-slot.is-trophy .tl-dot-on-line{width:9px;height:9px}
  .tl-pin-reveal{position:absolute;top:20px;text-align:center;white-space:nowrap;line-height:1.15}
  .tl-pin-num{display:inline-block;font-weight:700;font-size:.78rem;padding:1px 3px;color:#111827}
  .tl-pin-slot.is-trophy .tl-pin-num{color:#fff;padding:1px 6px;border-radius:6px;font-weight:800}
  .tl-pin-owner{font-size:.68rem;font-weight:700;border-radius:4px;padding:0 4px;margin-top:2px}
  .tl-pin-slot.tl-trophy-r1 .tl-trophy-badge{color:#9a2a14}.tl-pin-slot.tl-trophy-r1 .tl-dot-on-line{background:#9a2a14}.tl-pin-slot.tl-trophy-r1 .tl-pin-num{background:#882210}.tl-pin-slot.tl-trophy-r1 .tl-pin-owner{color:#7f1d1d;background:#fee2e2}
  .tl-pin-slot.tl-trophy-r2 .tl-trophy-badge{color:#94a3b8}.tl-pin-slot.tl-trophy-r2 .tl-dot-on-line{background:#94a3b8}.tl-pin-slot.tl-trophy-r2 .tl-pin-num{background:#475569}.tl-pin-slot.tl-trophy-r2 .tl-pin-owner{color:#1e293b;background:#e2e8f0}
  .tl-pin-slot.tl-trophy-r3 .tl-trophy-badge{color:#eab308}.tl-pin-slot.tl-trophy-r3 .tl-dot-on-line{background:#eab308}.tl-pin-slot.tl-trophy-r3 .tl-pin-num{background:#ca8a04}.tl-pin-slot.tl-trophy-r3 .tl-pin-owner{color:#92400e;background:#fef3c7}
  .tl-secret-wrap{position:relative;background:#fff;border-radius:8px}
  .tl-secret-overlay{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;pointer-events:none;font-weight:700;letter-spacing:.22em;color:#1e293b;z-index:1}
  .tl-secret-overlay.is-placeholder{letter-spacing:normal;font-weight:400;font-size:.88rem;color:#94a3b8}
  .tl-masked-input{color:transparent!important;text-shadow:none!important;caret-color:#0f172a;background:transparent!important;position:relative;z-index:2}
  .tl-avail-num{display:inline-flex;align-items:center;justify-content:center;min-width:30px;padding:2px 6px;border-radius:6px;font-weight:700;font-size:.82rem;background:#fef2f2;color:#b91c1c;border:1px solid #fecaca}
  .tl-countdown-sec{font-variant-numeric:tabular-nums;font-weight:800;font-size:1.1rem}
  @keyframes tlPulse{0%,100%{box-shadow:0 0 0 0 rgba(220,38,38,.35)}50%{box-shadow:0 0 0 6px rgba(220,38,38,0)}}
  .tl-countdown-urgent{animation:tlPulse .9s infinite}
</style>
<div id="tlStuApp" class="container-fluid py-2"></div>
<script>
var _tlPeek = false;
function tlStuRoundCard(r, myId) {
  var rCls = r.round === 1 ? 'tl-trophy-r1' : (r.round === 2 ? 'tl-trophy-r2' : 'tl-trophy-r3');
  var rLabel = r.round === 1 ? 'รอบ 1 · ทองแดง (+2)' : (r.round === 2 ? 'รอบ 2 · เงิน (+4)' : 'รอบ 3 · ทอง (+5)');
  var pinsHtml = r.pins.length ? r.pins.map(function(p) {
    var cls = p.hasTrophy ? ('is-trophy ' + rCls) : '';
    var badge = p.hasTrophy ? '<span class="tl-trophy-badge"><i class="bi bi-trophy-fill"></i></span>' : '';
    var pinIc = p.isCenter ? '<span class="tl-pin-icon" style="color:#dc2626;"><i class="bi bi-geo-alt-fill"></i></span>' : '<span class="tl-pin-icon"><i class="bi bi-pin-fill"></i></span>';
    return '<div class="tl-pin-slot ' + cls + '">' + badge + pinIc + '<span class="tl-dot-on-line"></span>' +
      '<div class="tl-pin-reveal"><span class="tl-pin-num">' + p.num + '</span>' +
      (p.hasTrophy ? '<div class="tl-pin-owner">' + DSGame.esc(p.code) + '</div>' : '') + '</div></div>';
  }).join('') : '<div class="text-center text-muted small w-100">ไม่มีตัวเลขที่รอดในรอบนี้</div>';
  return '<div class="tl-round-card mb-3"><div class="px-3 py-2 bg-light border-bottom small fw-bold d-flex justify-content-between">' +
    '<span>' + rLabel + '</span><span class="text-muted">หมุด ' + r.pins.length + ' ตัว</span></div>' +
    '<div class="tl-line-stage"><div class="tl-track ' + (r.pins.length <= 1 ? 'single-pin' : '') + '"><div class="tl-black-line"></div>' + pinsHtml + '</div></div></div>';
}

DSGame.onUpdate(function(ctx) {
  var el = document.getElementById('tlStuApp');
  var sess = ctx.session;
  var st = ctx.state || {};
  if (sess.status === 'waiting') { el.innerHTML = '<div class="alert alert-info py-2"><i class="bi bi-hourglass-split me-2"></i>รอครูเปิดรับตัวเลกรอบที่ 1...</div>'; return; }
  if (ctx.me && ctx.me.waiting_next_game) { el.innerHTML = '<div class="alert alert-warning py-2">เกมนี้เริ่มไปแล้ว กรุณารอเกมรอบถัดไป</div>'; return; }

  var phase = st.phase || 'open';
  var mySub = (ctx.mySubmission && ctx.mySubmission.payload) || {};
  var myScore = (st.scores && ctx.me && st.scores[ctx.me.id]) || 0;
  var cdHtml = '';
  if (sess.countdown_active) {
    var sec = Math.max(0, Math.ceil((sess.countdown_remaining_ms || 0) / 1000));
    cdHtml = '<div class="alert ' + (sec <= 10 ? 'alert-danger tl-countdown-urgent' : 'alert-warning') + ' py-2 mb-2">' +
      '<i class="bi bi-stopwatch-fill me-2"></i>รีบส่งด่วน! ครูเริ่มนับถอยหลัง เหลือเวลา <span class="tl-countdown-sec">' + sec + '</span> วินาที</div>';
  }

  var formHtml = '';
  if (phase === 'open' && sess.status === 'playing') {
    var maskCls = _tlPeek ? '' : 'tl-masked-input';
    formHtml = '<div class="card mb-3"><div class="card-header d-flex justify-content-between align-items-center">' +
      '<span class="fw-bold">ส่งตัวเลขลับรอบที่ ' + sess.current_round + ' / 3</span>' +
      '<div class="d-flex align-items-center gap-2">' +
        '<span class="badge bg-success">คะแนนฉัน: ' + myScore + '</span>' +
        '<button type="button" id="btnTlPeek" class="btn btn-sm btn-outline-secondary py-0 px-2"><i class="bi bi-eye' + (_tlPeek ? '-slash' : '') + ' me-1"></i>' + (_tlPeek ? 'ซ่อนเลข' : 'ดูเลขที่พิมพ์') + '</button>' +
      '</div></div>' +
      '<div class="card-body"><div class="row g-2">' +
        '<div class="col-md-6"><label class="small fw-bold mb-1">ฝั่งซ้าย (1–40)</label>' +
          '<div class="tl-secret-wrap border"><div id="ovN1" class="tl-secret-overlay ' + (_tlPeek ? 'd-none' : (mySub.n1 ? '' : 'is-placeholder')) + '">' + (mySub.n1 ? '••••' : 'ซ้าย 1–40') + '</div>' +
          '<input id="tlN1" type="number" min="1" max="40" class="form-control text-center fw-bold ' + maskCls + '" value="' + (mySub.n1 || '') + '"></div></div>' +
        '<div class="col-md-6"><label class="small fw-bold mb-1">ฝั่งขวา (41–80)</label>' +
          '<div class="tl-secret-wrap border"><div id="ovN2" class="tl-secret-overlay ' + (_tlPeek ? 'd-none' : (mySub.n2 ? '' : 'is-placeholder')) + '">' + (mySub.n2 ? '••••' : 'ขวา 41–80') + '</div>' +
          '<input id="tlN2" type="number" min="41" max="80" class="form-control text-center fw-bold ' + maskCls + '" value="' + (mySub.n2 || '') + '"></div></div>' +
      '</div><button id="btnTlSend" class="btn btn-primary btn-sm mt-3 fw-semibold"><i class="bi bi-send-fill me-1"></i>' + (mySub.n1 ? 'อัปเดตตัวเลขรอบนี้' : 'ส่งตัวเลขรอบที่ ' + sess.current_round) + '</button>' +
      (mySub.n1 ? ' <span class="badge bg-success ms-2">ส่งแล้ว (ปิดบังเพื่อความปลอดภัย)</span>' : '') +
      '</div></div>';
  } else {
    formHtml = '<div class="alert alert-secondary py-2 mb-3"><i class="bi bi-lock-fill me-2"></i>ปิดรับตัวเลกรอบที่ ' + sess.current_round + ' แล้ว · คะแนนสะสมของฉัน: <b>' + myScore + '</b></div>';
  }

  var remHtml = '';
  if (st.removed && st.removed.length) {
    remHtml = '<div class="card mb-3"><div class="card-header py-1 fw-bold small text-danger">ตัวเลขที่ถูกตัดออก (เลือกซ้ำไม่ได้)</div>' +
      '<div class="card-body py-2 d-flex flex-wrap gap-1">' +
      st.removed.slice().sort(function(a,b){return a-b;}).map(function(n){return '<span class="tl-avail-num">'+n+'</span>';}).join('') +
      '</div></div>';
  }

  var roundsHtml = (st.rounds || []).slice().reverse().map(function(r){ return tlStuRoundCard(r, ctx.me && ctx.me.id); }).join('');
  el.innerHTML = cdHtml + formHtml + remHtml + roundsHtml + '<div id="tlStuLb"></div>';

  var scores = st.scores || {};
  var rows = Object.keys(scores).filter(function(uid){ return scores[uid] > 0; }).map(function(uid) {
    var p = ctx.players.find(function(x){ return String(x.id) === String(uid); }) || { code: uid, full_name: '' };
    return { code: p.code, name: p.full_name, score: scores[uid], is_me: ctx.me && String(p.id) === String(ctx.me.id) };
  });
  DSGame.renderTop20(document.getElementById('tlStuLb'), rows);

  var n1El = document.getElementById('tlN1'), n2El = document.getElementById('tlN2');
  function syncMask() {
    [['tlN1','ovN1','ซ้าย 1–40'],['tlN2','ovN2','ขวา 41–80']].forEach(function(pair) {
      var inp = document.getElementById(pair[0]), ov = document.getElementById(pair[1]);
      if (!inp || !ov) return;
      if (_tlPeek) { ov.classList.add('d-none'); inp.classList.remove('tl-masked-input'); }
      else {
        ov.classList.remove('d-none'); inp.classList.add('tl-masked-input');
        if (inp.value) { ov.classList.remove('is-placeholder'); ov.textContent = '••••'; }
        else { ov.classList.add('is-placeholder'); ov.textContent = pair[2]; }
      }
    });
  }
  if (n1El) n1El.oninput = syncMask;
  if (n2El) n2El.oninput = syncMask;
  var btnPk = document.getElementById('btnTlPeek');
  if (btnPk) btnPk.onclick = function() {
    _tlPeek = !_tlPeek;
    btnPk.innerHTML = '<i class="bi bi-eye' + (_tlPeek ? '-slash' : '') + ' me-1"></i>' + (_tlPeek ? 'ซ่อนเลข' : 'ดูเลขที่พิมพ์');
    syncMask();
  };
  var btnSend = document.getElementById('btnTlSend');
  if (btnSend) btnSend.onclick = async function() {
    var n1 = parseInt(n1El.value, 10), n2 = parseInt(n2El.value, 10);
    if (!n1 || n1 < 1 || n1 > 40 || !n2 || n2 < 41 || n2 > 80) return alert('กรุณากรอกซ้าย 1–40 และขวา 41–80');
    var rem = st.removed || [];
    if (rem.indexOf(n1) >= 0 || rem.indexOf(n2) >= 0) return alert('ตัวเลขที่เลือกถูกตัดออกไปแล้ว กรุณาเลือกเลขอื่น');
    await DSGame.submit({ n1: n1, n2: n2 });
  };
});
</script>"""

FRUITBASKET_STAFF_CODE = """<style>
  .fb-open-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}
  @media(max-width:767.98px){.fb-open-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
  .fb-open-basket{border-radius:14px;border:2px solid #16a34a;background:linear-gradient(180deg,#f0fdf4 0%,#fff 78%);padding:10px 8px;text-align:center;box-shadow:0 3px 10px rgba(22,163,74,.12)}
  .fb-open-basket img{width:84px;height:84px;object-fit:contain;display:block;margin:4px auto}
  .fb-res-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}
  @media(max-width:991.98px){.fb-res-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
  .fb-res-card{border-radius:12px;border:2px solid #cbd5e1;background:#fff;padding:10px}
  .fb-res-card.status-eliminated{border-color:#ef4444;background:#fef2f2}
  .fb-res-card.status-tied_max{border-color:#f59e0b;background:#fffbeb}
  .fb-res-card.status-scored{border-color:#22c55e;background:#f0fdf4}
  .fb-res-card img{width:64px;height:64px;object-fit:contain}
  .fb-chat-log{max-height:175px;overflow-y:auto;background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:8px}
  .fb-countdown-sec{font-variant-numeric:tabular-nums;font-weight:800;font-size:1.05rem}
  @keyframes fbPulse{0%,100%{box-shadow:0 0 0 0 rgba(220,38,38,.35)}50%{box-shadow:0 0 0 6px rgba(220,38,38,0)}}
  .fb-countdown-urgent{animation:fbPulse .9s infinite}
</style>
<div id="fbStaffApp" class="container-fluid py-2"></div>
<script>
var FRUITS = [
  { key:'apple', name:'แอปเปิล' }, { key:'banana', name:'กล้วย' },
  { key:'orange', name:'ส้ม' }, { key:'grape', name:'องุ่น' },
  { key:'watermelon', name:'แตงโม' }, { key:'strawberry', name:'สตรอว์เบอร์รี' },
  { key:'mango', name:'มะม่วง' }, { key:'pineapple', name:'สับปะรด' },
  { key:'cherry', name:'เชอร์รี' }, { key:'kiwi', name:'กีวี' }
];
var FMAP = {}; FRUITS.forEach(function(f){ FMAP[f.key] = f; });

DSGame.onUpdate(function(ctx) {
  var el = document.getElementById('fbStaffApp');
  var sess = ctx.session;
  var st = ctx.state || {};
  if (sess.status === 'waiting') {
    el.innerHTML = '<div class="alert alert-success d-flex flex-wrap justify-content-between align-items-center gap-2">' +
      '<div><strong><i class="bi bi-basket2-fill me-1"></i>Fruit Basket (10 ตะกร้าผลไม้)</strong> — Login พร้อมเล่น <b>' + (sess.logged_in_ready_count || 0) + '</b> คน</div>' +
      '<button class="btn btn-success fw-bold" id="btnFbStart"><i class="bi bi-play-fill me-1"></i>เปิดรับการ์ดรอบที่ 1</button></div>';
    document.getElementById('btnFbStart').onclick = async function() {
      var res = await DSGame.startSession();
      var q = FRUITS.map(function(f){ return f.key; });
      for (var i = q.length - 1; i > 0; i--) { var j = Math.floor(Math.random()*(i+1)); var t=q[i]; q[i]=q[j]; q[j]=t; }
      var hands = {}, scores = {};
      (res.players || []).forEach(function(p) {
        hands[p.id] = {};
        FRUITS.forEach(function(f){ hands[p.id][f.key] = 1; });
        scores[p.id] = 0;
      });
      await DSGame.setState({ publicState: { phase: 'open', queue: q, hands: hands, scores: scores, roundResults: null, completedRounds: 0 }, currentRound: 1 });
    };
    return;
  }

  var q = st.queue || FRUITS.map(function(f){ return f.key; });
  var open4 = q.slice(0, 4);
  var queueNext = q.slice(4);
  var phase = st.phase || 'open';

  var cdHtml = '';
  if (sess.countdown_active) {
    var sec = Math.max(0, Math.ceil((sess.countdown_remaining_ms || 0) / 1000));
    cdHtml = '<div class="alert ' + (sec <= 10 ? 'alert-danger fb-countdown-urgent' : 'alert-warning') + ' py-2 d-flex justify-content-between align-items-center mb-2">' +
      '<span><i class="bi bi-stopwatch-fill me-1"></i>นับถอยหลัง <span class="fb-countdown-sec">' + sec + '</span> วินาที</span>' +
      '<button type="button" class="btn btn-sm btn-outline-dark" id="btnFbCancelCd">ยกเลิกจับเวลา</button></div>';
  }

  var bHtml = open4.map(function(k, idx) {
    return '<div class="fb-open-basket">' +
      '<div class="badge bg-success mb-1">ตำแหน่ง ' + (idx + 1) + ' (+' + (idx + 1) + ' คะแนน/ใบ)</div>' +
      '<img src="' + DSGame.staticBase + '/static/activities/fruitbasket/basket_' + k + '.svg">' +
      '<div class="fw-bold small">' + FMAP[k].name + '</div></div>';
  }).join('');

  var qStrip = queueNext.map(function(k){
    return '<span class="badge bg-light text-dark border">' + FMAP[k].name + '</span>';
  }).join(' ');

  var resHtml = '';
  if (phase !== 'open' && st.roundResults && st.roundResults.length) {
    resHtml = '<div class="fb-res-grid mb-3">' + st.roundResults.map(function(r) {
      var badge = r.status === 'eliminated' ? '<span class="badge bg-danger">คัดออก (0)</span>'
                : (r.status === 'tied_max' ? '<span class="badge bg-warning text-dark">เสมอ คืนการ์ด</span>'
                : '<span class="badge bg-success">+' + r.ptsPerCard + ' คะแนน/ใบ</span>');
      return '<div class="fb-res-card status-' + r.status + ' text-center">' +
        '<img src="' + DSGame.staticBase + '/static/activities/fruitbasket/basket_' + r.fruit + '.svg">' +
        '<div class="fw-bold small">' + FMAP[r.fruit].name + '</div>' +
        '<div class="small text-muted mb-1">ลงทั้งหมด ' + r.count + ' ใบ</div>' + badge + '</div>';
    }).join('') + '</div>';
  }

  var chatMsgs = (ctx.chat && ctx.chat.messages) || [];
  var chatHtml = chatMsgs.length ? chatMsgs.map(function(m) {
    return '<div class="small mb-1"><b>' + DSGame.esc(m.code) + ':</b> ' + DSGame.esc(m.message) + ' <span class="text-muted" style="font-size:.7rem">' + DSGame.esc(m.time || '') + '</span></div>';
  }).join('') : '<div class="text-muted small text-center py-2">ยังไม่มีข้อความแชทปั่น</div>';

  var controls = '<div class="d-flex flex-wrap gap-2 align-items-center mb-2">' +
    '<span class="badge bg-primary fs-6">รอบที่ ' + sess.current_round + '</span>' +
    '<span class="badge bg-secondary">ส่งแล้ว ' + ctx.submittedCount + '/' + ctx.players.length + ' คน</span>' +
    (phase === 'open' && sess.status === 'playing'
      ? '<div class="ms-auto d-flex flex-wrap gap-2">' +
          (!sess.countdown_active ? '<button class="btn btn-warning btn-sm fw-semibold text-dark" id="btnFbCd"><i class="bi bi-stopwatch me-1"></i>จับเวลา 30 วิ</button>' : '') +
          '<button class="btn btn-danger btn-sm fw-bold" id="btnFbClose"><i class="bi bi-lock-fill me-1"></i>ปิดรอบ &amp; สรุปตะกร้า</button>' +
        '</div>'
      : (sess.status === 'playing' ? '<button class="btn btn-success btn-sm ms-auto fw-bold" id="btnFbNext"><i class="bi bi-play-fill me-1"></i>เปิดรอบถัดไป</button>' : '<span class="badge bg-dark ms-auto fs-6">จบเกมแล้ว</span>')) +
    '</div>';

  el.innerHTML = controls + cdHtml +
    '<div class="fb-open-grid mb-2">' + bHtml + '</div>' +
    '<div class="small text-muted mb-3">คิวถัดไป: ' + qStrip + '</div>' +
    resHtml +
    '<div class="row g-3">' +
      '<div class="col-lg-8"><div id="fbLb"></div></div>' +
      '<div class="col-lg-4"><div class="card"><div class="card-header py-1 fw-bold small d-flex justify-content-between align-items-center">' +
        '<span><i class="bi bi-chat-dots-fill text-primary me-1"></i>ห้องแชทปั่น</span>' +
        '<button type="button" id="btnFbClrChat" class="btn btn-xs btn-outline-danger py-0 px-2">ล้างแชท</button>' +
      '</div><div class="card-body p-2"><div class="fb-chat-log">' + chatHtml + '</div></div></div></div>' +
    '</div>';

  var scores = st.scores || {};
  if ((st.completedRounds || 0) > 0) {
    var rows = ctx.players.filter(function(p) { return (scores[p.id] || 0) > 0; })
      .map(function(p) { return { code: p.code, name: p.full_name, score: scores[p.id] }; });
    DSGame.renderTop20(document.getElementById('fbLb'), rows);
  } else {
    document.getElementById('fbLb').innerHTML = '<div class="alert alert-light border small text-center">ยังไม่มีผลคะแนน TOP 20 (จะแสดงหลังสรุปรอบแรก)</div>';
  }

  var btnCd = document.getElementById('btnFbCd');
  if (btnCd) btnCd.onclick = function() { DSGame.startCountdown(30); };
  var btnCCd = document.getElementById('btnFbCancelCd');
  if (btnCCd) btnCCd.onclick = function() { DSGame.cancelCountdown(); };
  var btnClrC = document.getElementById('btnFbClrChat');
  if (btnClrC) btnClrC.onclick = function() { DSGame.clearChat(); };

  var btnClose = document.getElementById('btnFbClose');
  if (btnClose) btnClose.onclick = async function() {
    await DSGame.cancelCountdown();
    var subs = await DSGame.getSubmissions(sess.current_round);
    var hands = JSON.parse(JSON.stringify(st.hands || {}));
    var nextScores = Object.assign({}, scores);
    var counts = {}; open4.forEach(function(k){ counts[k] = 0; });
    var plays = [];
    ctx.players.forEach(function(p) {
      var h = hands[p.id] || {};
      var rem = Object.keys(h).reduce(function(a, k){ return a + (h[k] || 0); }, 0);
      if (rem <= 0) return;
      var sub = subs.find(function(s){ return String(s.user_id) === String(p.id); });
      var availOpen = open4.filter(function(k){ return (h[k] || 0) > 0; });
      var picked = sub && sub.payload && (h[sub.payload.fruit] || 0) > 0 ? sub.payload.fruit : null;
      if (!picked) {
        var pool = availOpen.length ? availOpen : Object.keys(h).filter(function(k){ return (h[k] || 0) > 0; });
        picked = pool[Math.floor(Math.random() * pool.length)];
      }
      if (counts[picked] !== undefined && availOpen.indexOf(picked) >= 0) counts[picked]++;
      plays.push({ pid: p.id, fruit: picked });
    });
    var maxC = Math.max.apply(null, open4.map(function(k){ return counts[k]; }));
    var tops = open4.filter(function(k){ return maxC > 0 && counts[k] === maxC; });
    var isTie = tops.length >= 2;
    var elim = tops.length === 1 ? tops[0] : null;
    if (!isTie) {
      plays.forEach(function(pl) {
        if (hands[pl.pid] && hands[pl.pid][pl.fruit] > 0) hands[pl.pid][pl.fruit]--;
        var idx = open4.indexOf(pl.fruit);
        if (idx >= 0 && pl.fruit !== elim) nextScores[pl.pid] = (nextScores[pl.pid] || 0) + counts[pl.fruit] * (idx + 1);
      });
    }
    var roundResults = open4.map(function(k, idx) {
      var status = (isTie && tops.indexOf(k) >= 0) ? 'tied_max' : (k === elim ? 'eliminated' : 'scored');
      return { fruit: k, count: counts[k], ptsPerCard: status === 'scored' ? (idx + 1) : 0, status: status };
    });
    var nextQ = q.slice(2).concat(q.slice(0, 2));
    var allEmpty = ctx.players.every(function(p){ return Object.keys(hands[p.id]||{}).reduce(function(a,k){return a+(hands[p.id][k]||0);},0)===0; });
    await DSGame.setState({
      publicState: { phase: 'closed', queue: nextQ, hands: hands, scores: nextScores, roundResults: roundResults, completedRounds: (st.completedRounds || 0) + 1 },
      status: allEmpty ? 'finished' : 'playing'
    });
  };
  var btnNext = document.getElementById('btnFbNext');
  if (btnNext) btnNext.onclick = async function() {
    await DSGame.setState({ publicState: Object.assign({}, st, { phase: 'open' }), currentRound: sess.current_round + 1 });
  };
});
</script>"""

FRUITBASKET_STUDENT_CODE = """<style>
  .fb-open-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}
  @media(max-width:767.98px){.fb-open-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
  .fb-open-basket{border-radius:14px;border:2px solid #16a34a;background:linear-gradient(180deg,#f0fdf4 0%,#fff 78%);padding:10px 8px;text-align:center;box-shadow:0 3px 10px rgba(22,163,74,.12)}
  .fb-open-basket img{width:80px;height:80px;object-fit:contain;display:block;margin:4px auto}
  .fb-hand-grid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:10px}
  @media(max-width:991.98px){.fb-hand-grid{grid-template-columns:repeat(3,minmax(0,1fr))}}
  @media(max-width:575.98px){.fb-hand-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
  .fb-hand-card{position:relative;border-radius:14px;border:2px solid #cbd5e1;background:#fff;padding:10px 8px 9px;text-align:center;cursor:pointer;user-select:none;transition:all .15s ease}
  .fb-hand-card:hover:not(:disabled){transform:translateY(-2px);box-shadow:0 4px 12px rgba(15,23,42,.12)}
  .fb-hand-card.in-open{border-color:#4ade80;background:#f0fdf4}
  .fb-hand-card.is-selected{border-color:#2563eb!important;background:#eff6ff!important;box-shadow:0 0 0 3px rgba(37,99,235,.25)}
  .fb-hand-card.is-disabled{opacity:.42;cursor:not-allowed;background:#f8fafc;filter:grayscale(.65)}
  .fb-hand-card img{width:68px;height:68px;object-fit:contain;display:block;margin:4px auto}
  .fb-qty-pill{position:absolute;top:6px;right:6px;font-size:.7rem;font-weight:800;padding:1px 6px;border-radius:999px;background:#334155;color:#fff}
  .fb-pick-badge{position:absolute;top:6px;left:6px;font-size:.7rem;font-weight:800;padding:1px 7px;border-radius:999px;background:#2563eb;color:#fff}
  .fb-res-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}
  @media(max-width:991.98px){.fb-res-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
  .fb-res-card{border-radius:12px;border:2px solid #cbd5e1;background:#fff;padding:10px}
  .fb-res-card.status-eliminated{border-color:#ef4444;background:#fef2f2}
  .fb-res-card.status-tied_max{border-color:#f59e0b;background:#fffbeb}
  .fb-res-card.status-scored{border-color:#22c55e;background:#f0fdf4}
  .fb-res-card img{width:60px;height:60px;object-fit:contain}
  .fb-chat-log{max-height:175px;overflow-y:auto;background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:8px}
  .fb-countdown-sec{font-variant-numeric:tabular-nums;font-weight:800;font-size:1.05rem}
  @keyframes fbPulse{0%,100%{box-shadow:0 0 0 0 rgba(220,38,38,.35)}50%{box-shadow:0 0 0 6px rgba(220,38,38,0)}}
  .fb-countdown-urgent{animation:fbPulse .9s infinite}
</style>
<div id="fbStuApp" class="container-fluid py-2"></div>
<script>
var FRUITS = [
  { key:'apple', name:'แอปเปิล' }, { key:'banana', name:'กล้วย' },
  { key:'orange', name:'ส้ม' }, { key:'grape', name:'องุ่น' },
  { key:'watermelon', name:'แตงโม' }, { key:'strawberry', name:'สตรอว์เบอร์รี' },
  { key:'mango', name:'มะม่วง' }, { key:'pineapple', name:'สับปะรด' },
  { key:'cherry', name:'เชอร์รี' }, { key:'kiwi', name:'กีวี' }
];
var FMAP = {}; FRUITS.forEach(function(f){ FMAP[f.key] = f; });

DSGame.onUpdate(function(ctx) {
  var el = document.getElementById('fbStuApp');
  var sess = ctx.session;
  var st = ctx.state || {};
  if (sess.status === 'waiting') { el.innerHTML = '<div class="alert alert-info py-2"><i class="bi bi-hourglass-split me-2"></i>รอครูเปิดรับการ์ดรอบที่ 1...</div>'; return; }
  if (ctx.me && ctx.me.waiting_next_game) { el.innerHTML = '<div class="alert alert-warning py-2">เกมนี้เริ่มไปแล้ว กรุณารอเกมรอบถัดไป</div>'; return; }

  var open4 = (st.queue || []).slice(0, 4);
  var queueNext = (st.queue || []).slice(4);
  var myHand = (st.hands && ctx.me && st.hands[ctx.me.id]) || {};
  var mySub = ctx.mySubmission && ctx.mySubmission.payload ? ctx.mySubmission.payload.fruit : null;
  var myScore = (st.scores && ctx.me && st.scores[ctx.me.id]) || 0;

  var cdHtml = '';
  if (sess.countdown_active) {
    var sec = Math.max(0, Math.ceil((sess.countdown_remaining_ms || 0) / 1000));
    cdHtml = '<div class="alert ' + (sec <= 10 ? 'alert-danger fb-countdown-urgent' : 'alert-warning') + ' py-2 mb-2">' +
      '<i class="bi bi-stopwatch-fill me-2"></i>รีบส่งด่วน! เหลือเวลา <span class="fb-countdown-sec">' + sec + '</span> วินาที</div>';
  }

  var bHtml = open4.map(function(k, idx) {
    return '<div class="fb-open-basket">' +
      '<span class="badge bg-success mb-1">+' + (idx + 1) + ' คะแนน/ใบ</span>' +
      '<img src="' + DSGame.staticBase + '/static/activities/fruitbasket/basket_' + k + '.svg">' +
      '<div class="fw-bold small">' + FMAP[k].name + '</div></div>';
  }).join('');
  var qStrip = queueNext.map(function(k){ return '<span class="badge bg-light text-dark border">' + FMAP[k].name + '</span>'; }).join(' ');

  var canDiscard = !open4.some(function(k){ return (myHand[k] || 0) > 0; });
  var hHtml = FRUITS.map(function(f) {
    var qty = myHand[f.key] || 0;
    var inOpen = open4.indexOf(f.key) >= 0;
    var ok = st.phase === 'open' && sess.status === 'playing' && qty > 0 && (inOpen || canDiscard);
    var picked = mySub === f.key;
    var cls = 'fb-hand-card ' + (picked ? 'is-selected ' : (inOpen ? 'in-open ' : '')) + (ok ? '' : 'is-disabled ') + 'js-fb-c';
    return '<button type="button" ' + (ok ? '' : 'disabled') + ' class="' + cls + '" data-f="' + f.key + '">' +
      (picked ? '<span class="fb-pick-badge">เลือกแล้ว</span>' : '') +
      '<span class="fb-qty-pill">' + qty + '</span>' +
      '<img src="' + DSGame.staticBase + '/static/activities/fruitbasket/' + f.key + '.svg">' +
      '<div class="small fw-bold">' + f.name + '</div></button>';
  }).join('');

  var resHtml = '';
  if (st.phase !== 'open' && st.roundResults && st.roundResults.length) {
    resHtml = '<div class="fb-res-grid mb-3">' + st.roundResults.map(function(r) {
      var badge = r.status === 'eliminated' ? '<span class="badge bg-danger">คัดออก (0)</span>'
                : (r.status === 'tied_max' ? '<span class="badge bg-warning text-dark">เสมอ คืนการ์ด</span>'
                : '<span class="badge bg-success">+' + r.ptsPerCard + ' คะแนน/ใบ</span>');
      return '<div class="fb-res-card status-' + r.status + ' text-center">' +
        '<img src="' + DSGame.staticBase + '/static/activities/fruitbasket/basket_' + r.fruit + '.svg">' +
        '<div class="fw-bold small">' + FMAP[r.fruit].name + '</div>' +
        '<div class="small text-muted mb-1">ลง ' + r.count + ' ใบ</div>' + badge + '</div>';
    }).join('') + '</div>';
  }

  var chatMsgs = (ctx.chat && ctx.chat.messages) || [];
  var chatHtml = chatMsgs.length ? chatMsgs.map(function(m) {
    return '<div class="small mb-1"><b>' + DSGame.esc(m.code) + ':</b> ' + DSGame.esc(m.message) + '</div>';
  }).join('') : '<div class="text-muted small text-center py-2">ยังไม่มีข้อความ</div>';

  el.innerHTML = cdHtml +
    '<div class="d-flex justify-content-between align-items-center mb-2">' +
      '<span class="badge bg-primary fs-6">รอบที่ ' + sess.current_round + '</span>' +
      '<span class="badge bg-success fs-6">คะแนนฉัน: ' + myScore + '</span>' +
    '</div>' +
    '<div class="fb-open-grid mb-2">' + bHtml + '</div>' +
    '<div class="small text-muted mb-3">คิวถัดไป: ' + qStrip + '</div>' +
    resHtml +
    '<div class="card mb-3"><div class="card-header py-1 fw-bold small">' +
      (canDiscard ? '<span class="text-warning"><i class="bi bi-info-circle me-1"></i>ไม่มีการ์ดที่ตรงตะกร้าเปิด — เลือกทิ้งการ์ด 1 ใบ</span>' : 'เลือกผลไม้ในมือลงตะกร้า (มากสุดคัดออก ที่เหลือรับคะแนน)') +
    '</div><div class="card-body p-2"><div class="fb-hand-grid">' + hHtml + '</div></div></div>' +
    '<div class="row g-3">' +
      '<div class="col-lg-8"><div id="fbStuLb"></div></div>' +
      '<div class="col-lg-4"><div class="card"><div class="card-header py-1 fw-bold small"><i class="bi bi-chat-dots-fill text-primary me-1"></i>แชทปั่น</div>' +
        '<div class="card-body p-2"><div class="fb-chat-log mb-2">' + chatHtml + '</div>' +
        '<div class="input-group input-group-sm"><input id="inpFbChat" class="form-control" placeholder="พิมพ์ข้อความ..." maxlength="150">' +
        '<button type="button" id="btnFbChat" class="btn btn-primary">ส่ง</button></div></div></div></div>' +
    '</div>';

  if ((st.completedRounds || 0) > 0) {
    var scores = st.scores || {};
    var rows = ctx.players.filter(function(p){ return (scores[p.id]||0)>0; })
      .map(function(p){ return { code: p.code, name: p.full_name, score: scores[p.id], is_me: ctx.me && p.id === ctx.me.id }; });
    DSGame.renderTop20(document.getElementById('fbStuLb'), rows);
  }
  el.querySelectorAll('.js-fb-c').forEach(function(b) {
    b.onclick = async function() { await DSGame.submit({ fruit: b.getAttribute('data-f') }); };
  });
  var btnChat = document.getElementById('btnFbChat');
  if (btnChat) btnChat.onclick = async function() {
    var inp = document.getElementById('inpFbChat');
    var msg = (inp.value || '').trim();
    if (!msg) return;
    inp.value = '';
    await DSGame.sendChat(msg);
  };
});
</script>"""


BUILTIN_GAME_SEEDS = [
    {
        'slug': 'masterlogic',
        'builtin_key': 'masterlogic',
        'title': 'MasterLogic',
        'icon': 'bi-grid-3x2-gap-fill',
        'color_class': 'text-warning',
        'description': 'เกมทายรหัสลับสี 4/6 ช่อง (ผู้ที่มาทีหลังเข้าเล่นได้ตลอด)',
        'sort_order': 10,
        'lock_latecomers': False,
        'supports_groups': True,
        'enable_chat': False,
        'rules_html': '<p>ผู้เล่นแข่งกันทายรหัสลับสีจากใบ้จำนวนตำแหน่งที่ถูกและจำนวนสีที่ถูก (สามารถสลับแก้ไขโค้ดเป็นโหมด Custom SDK ได้ในหน้าตั้งค่า)</p>',
        'staff_code': MASTERLOGIC_STAFF_CODE,
        'student_code': MASTERLOGIC_STUDENT_CODE,
    },
    {
        'slug': 'positionx',
        'builtin_key': 'positionx',
        'title': 'Position X',
        'icon': 'bi-layers-fill',
        'color_class': 'text-info',
        'description': 'เกมวางการ์ดตัวเลขหลบตำแหน่งที่ X คะแนนโทษน้อยสุดชนะ',
        'sort_order': 20,
        'lock_latecomers': True,
        'supports_groups': True,
        'enable_chat': False,
        'rules_html': '<p>เลือกการ์ดบนมือเรียงจากน้อยไปมากต่อท้ายแถว หากลงใบที่ X หรือต่ำกว่าทุกแถวต้องเก็บการ์ดเป็นคะแนนโทษ</p>',
        'staff_code': POSITIONX_STAFF_CODE,
        'student_code': POSITIONX_STUDENT_CODE,
    },
    {
        'slug': 'trophyline',
        'builtin_key': 'trophyline',
        'title': 'Trophy Line',
        'icon': 'bi-trophy-fill',
        'color_class': 'text-danger',
        'description': 'เกมเลือกตัวเลข 2 ฝั่ง 3 รอบ ชิงถ้วยทองแดง/เงิน/ทองแบบอนุกรม',
        'sort_order': 30,
        'lock_latecomers': True,
        'supports_groups': True,
        'enable_chat': False,
        'rules_html': '<p>เลือกตัวเลขฝั่งซ้ายและขวา 3 รอบ เลขไม่ซ้ำถูกวางบนเส้นเพื่อรับถ้วยรางวัลและโบนัสสะสม</p>',
        'staff_code': TROPHYLINE_STAFF_CODE,
        'student_code': TROPHYLINE_STUDENT_CODE,
    },
    {
        'slug': 'fruitbasket',
        'builtin_key': 'fruitbasket',
        'title': 'Fruit Basket',
        'icon': 'bi-basket2-fill',
        'color_class': 'text-success',
        'description': 'เกมตะกร้าผลไม้ 10 ชนิด เปิด 4 ตะกร้า คัดออกยอดสูงสุด & ห้องแชทปั่น',
        'sort_order': 40,
        'lock_latecomers': True,
        'supports_groups': True,
        'enable_chat': True,
        'rules_html': '<p>เปิด 4 ตะกร้าต่อรอบ เลื่อน 2 ตะกร้าต่อท้ายทุกรอบ ตะกร้าที่มีใบลงมากที่สุดถูกคัดออก ที่เหลือได้ (ใบ × คะแนนตำแหน่ง 1–4)</p>',
        'staff_code': FRUITBASKET_STAFF_CODE,
        'student_code': FRUITBASKET_STUDENT_CODE,
    },
]
