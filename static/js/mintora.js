(function(){
  var KEY = 'mintora-theme';
  var root = document.documentElement;
  var pref = localStorage.getItem(KEY) || 'auto';
  var prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
  root.setAttribute('data-theme', pref === 'dark' || (pref === 'auto' && prefersDark) ? 'dark' : 'light');
  var btn = document.getElementById('themeToggle');
  function sync(){
    var dark = root.getAttribute('data-theme') === 'dark';
    btn.querySelector('.theme-toggle-label').textContent = dark ? 'الوضع الفاتح' : 'الوضع الداكن';
    btn.querySelector('.theme-toggle-icon').textContent = dark ? '☀' : '☾';
    btn.setAttribute('aria-pressed', String(dark));
  }
  sync();
  btn.addEventListener('click', function(){
    var next = root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
    root.setAttribute('data-theme', next);
    localStorage.setItem(KEY, next);
    sync();
  });
})();

"use strict";

const ST = {new:"جديدة", working:"شغالة", done:"خلصت"};
let offices = [], tasks = [], reviews = [], hrRequests = [], officeLogicProfiles = [], officeFactoryDrafts = [], sandboxEnabled = false, catalog = [], logs = [], toolsBy = {}, skills = [], files = {attachments: [], outputs: []};
let gmailAccounts = [], gmailCurrentMessage = null, currentRole = "", walletData = {enabled: false}, walletSummaryData = null, walletAdminData = null, walletAdminTopups = [], walletAdminReservations = [], walletAdminSpendApprovals = [], walletAdminReconciliationData = null, platformUsageData = null, platformDirectoryData = null, platformAdminAuditData = null, walletPolicyData = null, openrouterCatalogData = null, freeModelCatalogData = null, platformRateCardData = null, openrouterCatalogVisibleCount = 60;
const ROLE_AR = {manager:"مدير المكتب", analyst:"محلل البيانات", executor:"منفذ المهام", monitor:"مراقب الجودة", research:"مساعد البحث", reporter:"كاتب التقارير", communicator:"منسق التواصل", supervisor:"المشرف النهائي"};
const STAGE = {received:"وصلت", routed:"اتوجّهت", awaiting_hr:"مستنية HR", awaiting_review:"مستنية المدير", planning:"المدير بيخطط", analysis:"التحليل", research:"البحث", execution:"التنفيذ", revision:"تعديل", monitoring:"مراقبة الجودة", reporting:"كتابة التقرير", communication:"التواصل", manager_review:"اعتماد المدير", supervisor_review:"مراجعة Supervisor", supervisor_rejected:"رفض Supervisor", awaiting_human_approval:"موافقة بشرية مطلوبة", qa_failed:"فشل الجودة", manager_rejected:"رفض المدير", published:"اتنشرت", failed:"فشلت"};
const ACTIVE = ["planning","analysis","research","execution","revision","monitoring","reporting","communication","manager_review","supervisor_review"];
const EVENT = {received:"وصول أمر", routed:"توجيه تلقائي", escalated_to_hr:"تصعيد للموارد البشرية", hr_approved:"اعتماد HR", reassigned:"إعادة توجيه", review_created:"مراجعة المدير", pipeline_started:"بدء التنفيذ", plan:"خطة وتقسيم العمل", agent_started:"بدأ وكيل", agent_finished:"انتهى وكيل", agent_failed:"فشل وكيل", supervisor_approved:"اعتماد Supervisor", supervisor_rejected:"رفض Supervisor", model_switched:"تبديل موديل", revision_requested:"طلب تعديل", published:"نشر", pipeline_failed:"فشل التنفيذ", routing_failed:"فشل التوجيه", status_changed:"تغيير حالة", skill:"مهارة", tool_run:"تشغيل أداة", tool_missing:"أداة ناقصة", media_plan:"خطة تعديل ميديا", file_converted:"تحويل ملف", file_skipped:"ملف اتخطى", deliverable_failed:"فشل تسليم ملف"};
let pollTimer = null;
let taskCursor = null, taskHasMore = false, taskLoadingMore = false;
function clearPollTimer(){
  if(pollTimer){ clearTimeout(pollTimer); pollTimer = null; }
}
function schedulePoll(){
  if(document.hidden || !tasks.some(t => ACTIVE.includes(t.stage))){
    clearPollTimer();
    return;
  }
  if(!pollTimer){
    pollTimer = setTimeout(() => {
      pollTimer = null;
      if(!document.hidden) loadAll();
    }, 3000);
  }
}
document.addEventListener("visibilitychange", () => {
  if(document.hidden) clearPollTimer();
  else if(tasks.some(t => ACTIVE.includes(t.stage))) loadAll();
});

const $ = id => document.getElementById(id);
const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));

function notify(msg){
  $("toast").textContent = msg;
  $("toast").classList.add("show");
  setTimeout(() => $("toast").classList.remove("show"), 2600);
}

let csrfToken = "";
const isTenantAdmin = () => ["owner", "admin", "superadmin"].includes(currentRole);
const isHR = () => currentRole === "hr";
const isPlatformAdmin = () => currentRole === "superadmin";
const isOfficeAdmin = () => isTenantAdmin() || isHR();
const canApproveSensitive = () => ["owner", "superadmin"].includes(currentRole);
function applyRoleUi(){
  const admin = isTenantAdmin();
  const officeAdmin = isOfficeAdmin();
  const owner = canApproveSensitive();
  const usageButton = $("platformUsageNav");
  if(usageButton) usageButton.classList.toggle("hidden", !isPlatformAdmin());
  const platformAdminButton = $("platformAdminNav");
  if(platformAdminButton) platformAdminButton.classList.toggle("hidden", !isPlatformAdmin());
  const rbacPendingPanel = $("rbacPendingReviewPanel");
  if(rbacPendingPanel) rbacPendingPanel.classList.toggle("hidden", !isPlatformAdmin());
  const reviewsButton = document.querySelector("[data-page='reviews']");
  if(reviewsButton) reviewsButton.classList.toggle("hidden", !admin);
  const hrButton = document.querySelector("[data-page='hr']");
  if(hrButton) hrButton.classList.toggle("hidden", !officeAdmin);
  const humanApprovalsPanel = $("humanApprovalsPanel");
  if(humanApprovalsPanel) humanApprovalsPanel.classList.toggle("hidden", !owner);
  $("addOfficeBtn").hidden = !officeAdmin;
  $("saveVoiceBtn").hidden = !admin;
  $("voiceText").readOnly = !admin;
}

async function api(path, options = {}){
  const method = String(options.method || "GET").toUpperCase();
  const headers = {...(options.headers || {})};
  if(!(options.body instanceof FormData)) headers["Content-Type"] = headers["Content-Type"] || "application/json";
  if(!["GET","HEAD","OPTIONS"].includes(method) && csrfToken) headers["X-CSRF-Token"] = csrfToken;
  const r = await fetch(path, {...options, method, headers, credentials:"same-origin"});
  let data = {};
  try { data = await r.json(); } catch(_) {}
  if(r.status === 401 && path !== "/api/auth/login"){
    csrfToken = "";
    $("app").classList.add("hidden");
    $("login").classList.remove("hidden");
  }
  if(!r.ok) throw new Error(data.error || ("HTTP " + r.status));
  return data;
}

async function loadApprovals(){
  const panel = $("approvalsList");
  if(!panel) return;
  try{
    const data = await api("/api/human-approvals?status=pending");
    const rows = data.approvals || [];
    panel.innerHTML = rows.map(item => `
      <article class="dcard mt-10">
        <h3>${esc(item.title || ("مهمة #" + item.task_id))}</h3>
        <div class="pct">${esc(item.scope)} | ${esc(item.created_at)}</div>
        <p>${esc(item.reason)}</p>
        <p class="hint">${esc(item.description || "")}</p>
        <div class="actions">
          <button class="primary" data-approval-decision="approve" data-task-id="${Number(item.task_id)}" data-result-sha="${esc(item.result_sha256)}">موافقة</button>
          <button class="danger" data-approval-decision="reject" data-task-id="${Number(item.task_id)}" data-result-sha="${esc(item.result_sha256)}">رفض</button>
        </div>
      </article>`).join("") || '<div class="empty">لا توجد موافقات معلّقة.</div>';
  }catch(error){ panel.textContent = error.message; }
}

async function loadCompanyBrain(){
  const approvedPanel = $("brainApprovedList");
  const pendingPanel = $("brainPendingList");
  if(!approvedPanel || !pendingPanel) return;
  $("brainPendingPanel").classList.toggle("hidden", !isTenantAdmin());
  try{
    const query = $("brainSearch")?.value.trim() || "";
    const approved = await api("/api/company-brain/entries?status=approved&q=" + encodeURIComponent(query));
    approvedPanel.innerHTML = (approved.entries || []).map(item => {
      let tags = [];
      try{ tags = JSON.parse(item.tags_json || "[]"); }catch(_){}
      return `<article class="dcard mt-10">
        <div class="pct">${esc(item.kind)} · ${esc(item.updated_at)}</div>
        <h3>${esc(item.title)}</h3><p>${esc(item.content)}</p>
        <div class="hint">${tags.map(esc).join(" · ")}</div>
        <div class="hint">المصدر: ${esc(item.source_ref || "غير محدد")} · الإصدار ${Number(item.version)}</div>
      </article>`;
    }).join("") || '<div class="empty">لا توجد معلومات معتمدة تطابق البحث.</div>';
    if(isTenantAdmin()){
      const pending = await api("/api/company-brain/entries?status=pending");
      pendingPanel.innerHTML = (pending.entries || []).map(item => `
        <article class="dcard mt-10">
          <div class="pct">${esc(item.kind)} · ${esc(item.created_at)} · مقدم الطلب: ${esc(item.created_by)}</div>
          <h3>${esc(item.title)}</h3><p>${esc(item.content)}</p>
          <div class="hint">بصمة المحتوى: <code dir="ltr">${esc(item.content_sha256)}</code></div>
          <div class="actions">
            <button class="primary" data-brain-decision="approve" data-brain-id="${esc(item.entry_id)}" data-brain-version="${Number(item.version)}" data-brain-sha="${esc(item.content_sha256)}">اعتماد وإضافته للذاكرة</button>
            <button class="danger" data-brain-decision="reject" data-brain-id="${esc(item.entry_id)}" data-brain-version="${Number(item.version)}" data-brain-sha="${esc(item.content_sha256)}">رفض</button>
          </div>
        </article>`).join("") || '<div class="empty">لا توجد معلومات تنتظر الاعتماد.</div>';
    }
  }catch(error){
    approvedPanel.textContent = error.message;
    if(pendingPanel) pendingPanel.textContent = error.message;
  }
}

async function loadApprovalCenter(){
  const panel = $("approvalCenterList");
  if(!panel) return;
  const admin = isTenantAdmin();
  panel.classList.toggle("hidden", !admin);
  if(!admin) return;
  try{
    const [data, approvedData, brainData, ingestionData, lessonData] = await Promise.all([
      api("/api/approval-center/requests?status=pending"),
      api("/api/approval-center/requests?status=approved"),
      api("/api/company-brain/entries?status=pending"),
      api("/api/company-brain/ingestion?status=quarantined"),
      canApproveSensitive() ? api("/api/learning/lessons?status=pending") : Promise.resolve({lessons: []})
    ]);
    const genericHtml = (data.requests || []).map(item => {
      const payload = item.action_payload || {};
      return `<article class="dcard mt-10">
        <div class="pct">إجراء عام · ${esc(item.action_type)} · ${esc(item.created_at)} · مقدم الطلب: ${esc(item.requester_id)}</div>
        <h3>طلب اعتماد إجراء</h3><p>${esc(item.reason)}</p>
        <pre dir="ltr"><code>${esc(JSON.stringify(payload, null, 2))}</code></pre>
        <div class="hint">تنتهي الصلاحية: ${esc(item.expires_at)} · بصمة الإجراء: <code dir="ltr">${esc(item.action_sha256)}</code></div>
        <div class="actions">
          <button class="primary" data-generic-approval="approve" data-approval-id="${esc(item.approval_id)}" data-approval-sha="${esc(item.action_sha256)}">اعتماد</button>
          <button class="danger" data-generic-approval="reject" data-approval-id="${esc(item.approval_id)}" data-approval-sha="${esc(item.action_sha256)}">رفض</button>
        </div>
      </article>`;
    }).join("");
    const executableHtml = (approvedData.requests || []).filter(item =>
      item.execution_status === "pending" && item.action_type === "company_brain.archive_entry"
    ).map(item => {
      const payload = item.action_payload || {};
      return `<article class="dcard mt-10">
        <div class="pct">اعتماد جاهز للتنفيذ · ${esc(item.action_type)} · ${esc(item.approver_id || "")}</div>
        <p>${esc(item.reason)}</p>
        <pre dir="ltr"><code>${esc(JSON.stringify(payload, null, 2))}</code></pre>
        <div class="hint">البصمة المعتمدة: <code dir="ltr">${esc(item.action_sha256)}</code></div>
        <button class="primary" data-approved-execute="1" data-approval-id="${esc(item.approval_id)}" data-approval-sha="${esc(item.action_sha256)}">تنفيذ الإجراء المعتمد</button>
      </article>`;
    }).join("");
    const ingestionHtml = (ingestionData.items || []).map(item => `<article class="dcard mt-10">
      <div class="pct">مصدر خارجي قيد العزل · ${esc(item.source_type)} · ${esc(item.created_at)}</div>
      <h3>${esc(item.title)}</h3>
      <p class="hint">مرجع المصدر: ${esc(item.source_ref)} · بصمة المحتوى: <code dir="ltr">${esc(item.content_sha256)}</code></p>
      <p>المحتوى معزول عن سياق الذكاء الاصطناعي حتى انتهاء المراجعة.</p>
      <div class="actions">
        <button class="primary" data-ingestion-decision="promote" data-ingestion-id="${esc(item.id)}">نقل إلى Company Brain للمراجعة</button>
        <button class="danger" data-ingestion-decision="reject" data-ingestion-id="${esc(item.id)}">رفض المصدر</button>
      </div>
    </article>`).join("");
    const brainHtml = (brainData.entries || []).map(item => `<article class="dcard mt-10">
      <div class="pct">Company Brain · ${esc(item.kind)} · مقدم الطلب: ${esc(item.created_by)}</div>
      <h3>${esc(item.title)}</h3><p>${esc(item.content)}</p>
      <div class="hint">بصمة المحتوى: <code dir="ltr">${esc(item.content_sha256)}</code></div>
      <div class="actions">
        <button class="primary" data-brain-center-decision="approve" data-brain-id="${esc(item.entry_id)}" data-brain-version="${Number(item.version)}" data-brain-sha="${esc(item.content_sha256)}">اعتماد للذاكرة</button>
        <button class="danger" data-brain-center-decision="reject" data-brain-id="${esc(item.entry_id)}" data-brain-version="${Number(item.version)}" data-brain-sha="${esc(item.content_sha256)}">رفض</button>
      </div>
    </article>`).join("");
    const lessonHtml = (lessonData.lessons || []).map(item => `<article class="dcard mt-10">
      <div class="pct">درس مؤسسي · ${esc(item.created_at)} · المكتب: ${esc(item.office_id ?? "عام")}</div>
      <p>${esc(item.lesson)}</p><p class="hint">السبب الجذري: ${esc(item.root_cause || "غير محدد")}</p>
      <button class="primary" data-lesson-center-approval="${Number(item.id)}" data-lesson-sha="${esc(item.content_sha256)}">اعتماد الدرس</button>
    </article>`).join("");
    panel.innerHTML =
      (genericHtml ? '<h4>طلبات الإجراءات العامة</h4>' + genericHtml : '') +
      (executableHtml ? '<h4 class="mt-10">إجراءات معتمدة وجاهزة للتنفيذ</h4>' + executableHtml : '') +
      (ingestionHtml ? '<h4 class="mt-10">مصادر خارجية قيد المراجعة والعزل</h4>' + ingestionHtml : '') +
      (brainHtml ? '<h4 class="mt-10">معلومات Company Brain</h4>' + brainHtml : '') +
      (lessonHtml ? '<h4 class="mt-10">الدروس المؤسسية</h4>' + lessonHtml : '') ||
      '<div class="empty">لا توجد طلبات اعتماد معلّقة.</div>';
  }catch(error){ panel.textContent = error.message; }
}

async function loadGmailAccounts(){
  const panel = $("gmailAccountsPanel");
  if(!panel) return;
  try{
    const data = await api("/api/gmail/accounts");
    gmailAccounts = data.accounts || [];
    if(!gmailAccounts.length){
      panel.innerHTML = '<div class="empty">لا توجد حسابات Gmail متصلة ومتاحة لهذا المستخدم. الحسابات المخفية لا تُرسل من الخادم أصلًا.</div>';
      return;
    }
    const rows = await Promise.all(gmailAccounts.map(async account => {
      let allowlist = [];
      if(account.is_owner){
        try{ allowlist = (await api(`/api/gmail/accounts/${encodeURIComponent(account.id)}/quick-reply-allowlist`)).addresses || []; }
        catch(_){ allowlist = []; }
      }
      return `
        <div class="row row--spread-wrap">
          <div><strong dir="ltr">${esc(account.email)}</strong><div class="pct">${account.visibility === "private" ? "خاص — المالك فقط" : "مشترك — بصلاحيات صريحة"}</div></div>
          <div class="actions">
            <button class="secondary" data-gmail-activate="${esc(account.id)}">تبديل إلى هذا الحساب</button>
            ${account.is_owner ? `<button class="secondary" data-gmail-visibility="${esc(account.id)}" data-next-visibility="${account.visibility === "private" ? "shared" : "private"}">${account.visibility === "private" ? "إتاحة بموافقة منفصلة" : "إخفاء الحساب"}</button>` : ""}
          </div>
          ${account.is_owner ? `<div class="w-full mt-8"><label>عناوين الرد السريع المسموح بها</label><div class="actions"><input type="email" id="gmailAllowInput-${esc(account.id)}" placeholder="name@example.com"><button class="secondary" data-gmail-allow-add="${esc(account.id)}">إضافة عنوان</button></div><div class="pct">${allowlist.map(email => `<span class="pill">${esc(email)} <button type="button" data-gmail-allow-remove="${esc(account.id)}" data-email="${esc(email)}" aria-label="إزالة العنوان">×</button></span>`).join(" ") || "لا توجد عناوين مضافة بعد."}</div></div>` : ""}
        </div>`;
    }));
    panel.innerHTML = rows.join("");
  }catch(error){
    panel.textContent = error.message || "تعذر تحميل حسابات Gmail.";
  }
}

async function loadAll(){
  const previousTasks = tasks.slice();
  const previousTaskCursor = taskCursor;
  const previousTaskHasMore = taskHasMore;
  try{
    const adminAccess = isTenantAdmin();
    const officeAdminAccess = isOfficeAdmin();
    const platformAdminAccess = isPlatformAdmin();
    if(platformAdminAccess && $("usageMonth") && !$("usageMonth").value) $("usageMonth").value = new Date().toISOString().slice(0,7);
    const usageMonth = $("usageMonth")?.value || new Date().toISOString().slice(0,7);
    const [o, t, rv, hr, lp, wallet, walletSummary, walletAdmin, walletTopups, walletReservations, walletSpendApprovals, m, lg, tl, fl, sk, usage, walletPolicy, openrouterCatalog, freeModelCatalog, rateCard, sandboxState] = await Promise.all([
      api("/api/offices"),
      api("/api/tasks?limit=50"),
      adminAccess ? api("/api/manager/reviews?status=pending_manager_review") : Promise.resolve({reviews: []}),
      officeAdminAccess ? api("/api/hr/requests?status=pending_creation") : Promise.resolve({requests: []}),
      officeAdminAccess ? api("/api/office-logic/profiles") : Promise.resolve({profiles: []}),
      api("/api/wallet/demo").catch(() => ({enabled: false})),
      api("/api/wallet/summary?month=" + encodeURIComponent(usageMonth)).catch(() => null),
      platformAdminAccess ? api("/api/wallet/admin/summary").catch(() => null) : Promise.resolve(null),
      platformAdminAccess ? api("/api/wallet/topup-requests?status=pending").catch(() => ({requests: []})) : Promise.resolve({requests: []}),
      platformAdminAccess ? api("/api/wallet/admin/reservations").catch(() => ({reservations: []})) : Promise.resolve({reservations: []}),
      platformAdminAccess ? api("/api/wallet/admin/spend-approvals").catch(() => ({approvals: []})) : Promise.resolve({approvals: []}),
      api("/api/models"),
      api("/api/log?limit=300"),
      api("/api/tools"),
      api("/api/files"),
      api("/api/skills"),
      platformAdminAccess ? api("/api/admin/usage/trends?month=" + encodeURIComponent(usageMonth)) : Promise.resolve(null),
      api("/api/wallet/policy").catch(() => null),
      api("/api/openrouter/models").catch(() => null),
      platformAdminAccess ? api("/api/admin/models/free-catalog").catch(() => null) : Promise.resolve(null),
      platformAdminAccess ? api("/api/admin/pricing/rate-card").catch(() => null) : Promise.resolve(null),
      api("/api/sandbox/status").catch(() => ({enabled: false})),
    ]);
    offices = o.offices;
    const latestTasks = t.tasks || [];
    const latestTaskIds = new Set(latestTasks.map(item => String(item.id)));
    tasks = [
      ...latestTasks,
      ...previousTasks.filter(item => !latestTaskIds.has(String(item.id))),
    ].sort((a, b) => Number(b.id) - Number(a.id));
    if(previousTasks.length > latestTasks.length){
      taskCursor = previousTaskCursor;
      taskHasMore = previousTaskHasMore;
    }else{
      taskCursor = t.next_cursor ?? null;
      taskHasMore = t.has_more === true;
    }
    reviews = rv.reviews;
    hrRequests = hr.requests;
    officeLogicProfiles = lp.profiles || [];
    officeFactoryDrafts = officeAdminAccess ? ((await api("/api/office-factory/drafts").catch(() => ({drafts: []}))).drafts || []) : [];
    sandboxEnabled = sandboxState?.enabled === true || sandboxState?.office_factory_test_enabled === true;
    walletData = wallet;
    walletAdminData = walletAdmin;
    walletAdminTopups = walletTopups.requests || [];
    walletAdminReservations = walletReservations.reservations || [];
    walletAdminSpendApprovals = walletSpendApprovals.approvals || [];
    catalog = m.models;
    openrouterCatalogData = openrouterCatalog;
    freeModelCatalogData = freeModelCatalog;
    platformRateCardData = rateCard?.rate_card || null;
    renderTaskModelOptions($("modelSelect")?.value || "");
    logs = lg.events;
    toolsBy = tl.tools;
    files = fl;
    skills = sk.skills;
    platformUsageData = usage;
    if(platformAdminAccess){
      try{
        platformDirectoryData = await api("/api/admin/overview?month=" + encodeURIComponent(usageMonth));
      }catch(directoryError){
        platformDirectoryData = null;
        notify("تعذر تحديث دليل المنصة: " + directoryError.message);
      }
      try{
        platformAdminAuditData = await api("/api/admin/audit?limit=40");
      }catch(auditError){
        platformAdminAuditData = null;
        notify("تعذر تحميل سجل إدارة المنصة: " + auditError.message);
      }
    }else{
      platformDirectoryData = null;
      platformAdminAuditData = null;
    }
    walletPolicyData = walletPolicy;
  }catch(e){
    notify("تعذر تحميل البيانات من السيرفر: " + e.message);
  }
  renderAll();
  await loadGmailAccounts();
}

function renderWalletReconciliation(data){
  const rows = data?.rows || [];
  $("walletReconciliation").innerHTML = rows.length ? `
    <h4>مطابقة استهلاك المزود مع خصم المحفظة — ${esc(data.month)}</h4>
    <div class="table-scroll"><table class="usage-table"><thead><tr>
      <th>العميل</th><th>استهلاك المزود (وحدات)</th><th>خصم المحفظة الفعلي</th><th>فرق الاستدعاءات</th><th>الفرق</th><th>التقديري</th><th>حجوزات معلقة</th><th>الحالة</th>
    </tr></thead><tbody>${rows.map(item => `<tr>
      <td>${esc(item.tenant_id)}</td>
      <td>${Number(item.provider_reported_units || 0).toLocaleString("en-US")}</td>
      <td>${Number(item.wallet_provider_reported_units || 0).toLocaleString("en-US")}</td>
      <td>${Number(item.difference_calls || 0).toLocaleString("en-US")}</td>
      <td>${Number(item.difference_units || 0).toLocaleString("en-US")}</td>
      <td>${Number(item.wallet_estimated_units || 0).toLocaleString("en-US")}</td>
      <td>${Number(item.pending_reserved_units || 0).toLocaleString("en-US")}</td>
      <td>${esc(item.status)}</td>
    </tr>`).join("")}</tbody></table></div>
    <div class="wallet-demo-label">هذه مراجعة قراءة فقط؛ لا تُعدّل الأرصدة أو السجلات تلقائياً.</div>
  ` : '<div class="wallet-demo-label">لا توجد سجلات للمطابقة في هذه الفترة.</div>';
}

function renderWallet(){
  const panel = $("walletPanel");
  if(!walletSummaryData && !walletData?.enabled && !walletAdminData){
    panel.classList.add("hidden");
    return;
  }
  panel.classList.remove("hidden");
  const totals = walletSummaryData?.totals || {};
  const quota = walletSummaryData?.token_quota || {};
  const format = value => Number(value || 0).toLocaleString("en-US");
  $("walletBalance").textContent = walletData?.enabled
    ? format(walletData.balance) + " وحدة Mintora (تجريبي)"
    : format(quota.available_today) + " توكنز";
  $("walletTopup").textContent = walletData?.enabled
    ? format(walletData.total_topup) + " وحدة (تجريبي)"
    : format(totals.provider_reported_mintora_units) + " وحدة";
  $("walletSpent").textContent = walletData?.enabled
    ? format(walletData.total_spent) + " وحدة (تجريبي)"
    : format(totals.provider_reported_tokens) + " توكنز";
  $("walletBalanceLabel").textContent = walletData?.enabled ? "رصيد العرض التجريبي" : "المتاح من حصة التوكنز اليوم";
  $("walletTopupLabel").textContent = walletData?.enabled ? "إجمالي شحن تجريبي" : "وحدات Mintora المسجلة";
  $("walletSpentLabel").textContent = walletData?.enabled ? "استهلاك تجريبي" : "توكنز المزود المسجلة";
  const records = walletSummaryData?.records || [];
  const customerTopups = walletSummaryData?.topup_requests || [];
  const providerReported = records.filter(item => item.usage_source === "provider_reported");
  const officeReview = walletSummaryData?.wallet_office_review || {};
  const providerModelCount = Number(officeReview.metrics?.provider_model_count ?? new Set(providerReported.map(item => String(item.provider || "") + "::" + String(item.model || ""))).size);
  const pendingTopupCount = isPlatformAdmin()
    ? walletAdminTopups.length
    : customerTopups.filter(item => item.status === "pending").length;
  const pendingReservationCount = isPlatformAdmin()
    ? walletAdminReservations.length
    : (walletSummaryData?.wallet_reservations || []).length;
  const rows = records.map(item => `<tr>
    <td>${format(item.usage_rank)}</td>
    <td>${esc(item.usage_classification || "")}</td>
    <td>${esc(item.usage_source === "simulated" ? "محاكاة" : "فعلي من المزود")}</td>
    <td>${esc(item.provider)}</td>
    <td dir="ltr">${esc(item.model)}</td>
    <td>${format(item.input_units)}</td>
    <td>${format(item.output_units)}</td>
    <td>${format(item.total_units)}</td>
    <td>${item.mintora_total_units == null ? "—" : format(item.mintora_total_units)}</td>
    <td dir="ltr">${item.estimated_cost == null ? "—" : Number(item.estimated_cost).toFixed(6) + " USD"}</td>
    <td>${esc(item.pricing_status || "غير متاح")}</td>
  </tr>`).join("");
  const quotaText = `حصة اليوم: ${format(quota.daily_limit)} | محجوز/مرسل: ${format(quota.reserved_or_submitted_today)} | متاح: ${format(quota.available_today)} توكنز`;
  const financialText = walletSummaryData?.financial_ledger?.message || "لا توجد بيانات مالية مفعّلة.";
  $("walletUsageSummary").innerHTML = `
    <div class="wallet-demo-label">${esc(quotaText)}</div>
    <div class="wallet-demo-label">رصيد وحدات Mintora: ${format(walletSummaryData?.wallet_units_ledger?.balance_units)} | محجوز: ${format(walletSummaryData?.wallet_units_ledger?.reserved_units)} | متاح: ${format(walletSummaryData?.wallet_units_ledger?.available_units)}</div>
    <div class="table-scroll"><table class="usage-table"><thead><tr>
      <th>الترتيب</th><th>التصنيف</th><th>المصدر</th><th>المزوّد</th><th>الموديل</th><th>إدخال</th><th>إخراج</th><th>الإجمالي</th><th>وحدات Mintora</th><th>تكلفة المزود</th><th>التسعير</th>
    </tr></thead><tbody>${rows || '<tr><td colspan="11">لا يوجد استهلاك مسجل لهذا الشهر.</td></tr>'}</tbody></table></div>
    <div class="wallet-demo-label">${esc(financialText)}</div>`;
  $("walletTopupRequests").innerHTML = customerTopups.length ? customerTopups.map(item =>
    `<div class="wallet-topup-row"><b>${esc(item.status)}</b> — ${format(item.amount_minor)} ${esc(item.currency)} — مرجع: ${esc(item.receipt_ref)}</div>`
  ).join("") : '<div class="wallet-demo-label">لا توجد طلبات شحن مسجلة.</div>';
  const recommendations = officeReview.recommendations || walletSummaryData?.recommendations || [];
  const walletOfficeOverview = $("walletOfficeOverview");
  const walletOfficeStatus = $("walletOfficeStatus");
  if(walletOfficeOverview && walletOfficeStatus){
    walletOfficeStatus.textContent = officeReview.status === "ready" ? "مراجعة سجلات المحفظة" : "لا توجد بيانات كافية للمراجعة";
    walletOfficeOverview.innerHTML = `
      <div class="wallet-office-metrics">
        <div><small>مزود/موديل تمت مراجعته</small><strong>${format(providerModelCount)}</strong></div>
        <div><small>توصيات للمراجعة</small><strong>${format(recommendations.length + (walletSummaryData?.quota_recommendation ? 1 : 0))}</strong></div>
        <div><small>حجوزات معلقة</small><strong>${format(pendingReservationCount)}</strong></div>
        <div><small>طلبات شحن معلقة</small><strong>${format(pendingTopupCount)}</strong></div>
        <div><small>خصم فعلي من المزود</small><strong>${format(officeReview.ledger_review?.provider_reported_debits_units)}</strong></div>
        <div><small>خصم تقديري</small><strong>${format(officeReview.ledger_review?.estimated_debits_units)}</strong></div>
        <div><small>الرصيد المتاح</small><strong>${format(officeReview.ledger_review?.available_units)}</strong></div>
      </div>
      <div class="hint">${officeReview.usage_status === "ready" ? "راجع المكتب " + format(officeReview.metrics?.provider_calls) + " استدعاء فعلياً بإجمالي " + format(officeReview.metrics?.provider_tokens) + " توكنز؛ وتظل السجلات المحاكاة مستبعدة من التوصيات." : "لا يصدر المكتب توصية تغيير موديل أو خطة اعتماداً على المحاكاة وحدها أو عند غياب بيانات مزود فعلية."}</div>`;
  }
  $("walletRecommendations").innerHTML = recommendations.length
    ? `<h4>مراجعة الاستخدام والتوصيات</h4>` + recommendations.map(item =>
        `<div class="wallet-topup-row"><b>${esc(item.model)}</b> — ${format(item.calls)} استدعاء — ${format(item.tokens)} توكنز — ${Number(item.cost_usd || 0).toFixed(6)} USD
          <div class="hint">${esc(item.message)}</div>
          ${item.alternative_candidate ? `<div class="hint">مرشح للمقارنة: ${esc(item.alternative_provider)} / ${esc(item.alternative_candidate)}</div>` : ""}
          <div class="hint">أي تغيير موديل أو خطة يحتاج موافقة المدير العام؛ لا يوجد تبديل تلقائي.</div>
        </div>`
      ).join("")
    : '<div class="wallet-demo-label">لا توجد توصيات تغيير بناءً على بيانات هذه الفترة.</div>';
  const quotaRecommendation = walletSummaryData?.quota_recommendation;
  if(quotaRecommendation){
    $("walletRecommendations").insertAdjacentHTML("beforeend",
      `<div class="wallet-topup-row"><b>مراجعة الحصة اليومية (${format(quotaRecommendation.usage_percent)}%)</b>
        <div class="hint">${esc(quotaRecommendation.message)}</div>
        <div class="hint">التغيير لا يتم تلقائياً ويتطلب موافقة المدير العام.</div>
      </div>`);
  }
  const pendingReservations = walletSummaryData?.wallet_reservations || [];
  $("walletPendingReservations").innerHTML = pendingReservations.length ? `<h4>حجوزات قيد المراجعة</h4>` + pendingReservations.map(item =>
    `<div class="wallet-topup-row">${format(item.reserved_units)} وحدة Mintora — ${esc(item.state)} — ${esc(item.model || "")}</div>`
  ).join("") : "";
  const transactions = walletSummaryData?.wallet_transactions || [];
  $("walletLedgerHistory").innerHTML = `<h4>سجل معاملات المحفظة</h4>` + (transactions.length ? transactions.map(item =>
    `<div class="wallet-topup-row"><b>${esc(item.transaction_type)}</b> — ${format(item.amount_units)} وحدة Mintora — ${item.usage_source === "estimated" ? "تقديري" : item.usage_source === "provider_reported" ? "مبلغ حسب بيانات المزود" : ""} — ${item.amount_minor == null ? "لا يوجد مبلغ نقدي" : format(item.amount_minor) + " (أصغر وحدة) " + esc(item.currency || "")} — ${esc(item.receipt_ref || "استهلاك مزود")} — ${esc(item.created_at)}</div>`
  ).join("") : '<div class="wallet-demo-label">لا توجد معاملات مسجلة بعد.</div>');
  const requestPanel = $("walletTopupRequestPanel");
  requestPanel.classList.toggle("hidden", !isTenantAdmin() || isPlatformAdmin());
  const adminPanel = $("walletAdminPanel");
  adminPanel.classList.toggle("hidden", !isPlatformAdmin());
  if(isPlatformAdmin()){
    $("walletUsageSummary").insertAdjacentHTML("afterbegin",
      `<div class="wallet-demo-label">رصيد حساب المنصة: ${format(walletAdminData?.platform_reserve_units)} وحدة Mintora</div>`);
    $("walletAdminTopupRequests").innerHTML = walletAdminTopups.length ? walletAdminTopups.map(item =>
      `<div class="wallet-topup-row">
        <b>${esc(item.tenant_id)}</b> — ${format(item.amount_minor)} (أصغر وحدة) ${esc(item.currency)} — إيصال: ${esc(item.receipt_ref)}
        <div class="form-grid">
          <div class="field"><label>وحدات Mintora المراد تحويلها</label><input type="number" min="1" data-wallet-units="${esc(item.request_id)}"></div>
          <div class="field"><label>مفتاح منع التكرار</label><input data-wallet-idem="${esc(item.request_id)}" value="wallet-${esc(item.request_id)}"></div>
        </div>
        <button class="primary" type="button" data-wallet-approve="${esc(item.request_id)}">اعتماد وتحويل</button>
        <button class="secondary" type="button" data-wallet-reject="${esc(item.request_id)}">رفض الطلب</button>
      </div>`
    ).join("") : '<div class="wallet-demo-label">لا توجد طلبات شحن معلقة.</div>';
    $("walletAdminReservations").innerHTML = walletAdminReservations.length ? walletAdminReservations.map(item =>
      `<div class="wallet-topup-row">
        <b>${esc(item.tenant_id)}</b> — ${format(item.reserved_units)} وحدة محجوزة — ${esc(item.state)} — ${esc(item.model || "")}
        <div class="field"><label>سبب المراجعة / إثبات عدم الخصم</label><input data-wallet-release-reason="${esc(item.reservation_id)}" maxlength="500"></div>
        <button class="secondary" type="button" data-wallet-release="${esc(item.reservation_id)}">تحرير الحجز بعد التحقق</button>
      </div>`
    ).join("") : '<div class="wallet-demo-label">لا توجد حجوزات معلقة للمراجعة.</div>';
    $("walletSpendApprovals").innerHTML = walletAdminSpendApprovals.length ? walletAdminSpendApprovals.map(item =>
       `<div class="wallet-topup-row">
         <b>العميل: ${esc(item.tenant_id)} — المهمة #${format(item.task_id)}</b>
         <div>الدور: ${esc(item.agent_role)} | المزوّد: ${esc(item.provider)} | الموديل: <code dir="ltr">${esc(item.model)}</code></div>
         <div>التقدير: <strong>${format(item.estimated_units)} وحدة Mintora</strong> | إدخال: ${format(item.estimated_input_tokens)} توكن | إخراج: ${format(item.estimated_output_tokens)} توكن</div>
         <div class="hint">السياسة: ${esc(item.policy_version_id)} | بطاقة الأسعار: ${esc(item.rate_version)} | مقدم الطلب: ${esc(item.requester_id)} | الحالة: ${esc(item.status)}</div>
         ${item.status === "pending_gm" ? `<button class="primary" type="button" data-wallet-spend-decision="approve" data-approval-id="${esc(item.approval_id)}">اعتماد الإنفاق</button>
         <button class="secondary" type="button" data-wallet-spend-decision="reject" data-approval-id="${esc(item.approval_id)}">رفض الإنفاق</button>` : ""}
       </div>`
     ).join("") : '<div class="wallet-demo-label">لا توجد طلبات إنفاق معلقة أو قيد التنفيذ.</div>';
     if(walletAdminReconciliationData) renderWalletReconciliation(walletAdminReconciliationData);
  }
  const contacts = [];
  const email = String(walletData?.support_email || "").trim();
  if(/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)){
    contacts.push('<a href="mailto:' + esc(email) + '">البريد: ' + esc(email) + '</a>');
  }
  const phone = String(walletData?.support_whatsapp || "").replace(/\D/g, "");
  if(phone.length >= 8 && phone.length <= 15){
    contacts.push('<a href="https://wa.me/' + phone + '" target="_blank" rel="noopener noreferrer">واتساب الدعم: ' + esc(walletData.support_whatsapp) + '</a>');
  }
  const supportUrl = String(walletData?.support_url || "").trim();
  if(/^https:\/\/[^\s<>"']+$/i.test(supportUrl)){
    contacts.push('<a href="' + esc(supportUrl) + '" target="_blank" rel="noopener noreferrer">صفحة الدعم</a>');
  }
  $("walletContacts").innerHTML = contacts.join("") || '<span class="wallet-demo-label">قنوات الدعم لم تُضبط بعد.</span>';
}

function renderPlatformAdminAudit(){
  const panel = $("platformAdminAudit");
  if(!panel || !isPlatformAdmin()) return;
  const events = platformAdminAuditData?.events || [];
  if(!platformAdminAuditData){
    panel.innerHTML = '<div class="empty">سجل الإدارة غير متاح حاليًا.</div>';
    return;
  }
  panel.innerHTML = events.length ? `
    <div class="table-scroll"><table class="usage-table"><thead><tr><th>التاريخ</th><th>الحدث</th><th>الطريقة</th><th>المسار</th><th>النتيجة</th><th>معرّف الطلب</th></tr></thead><tbody>
    ${events.map(item => `<tr><td>${esc(item.created_at)}</td><td>${esc(item.action)}</td><td>${esc(item.method)}</td><td dir="ltr">${esc(item.path)}</td><td>${Number(item.status_code || 0)}</td><td dir="ltr">${esc(item.request_id)}</td></tr>`).join("")}
    </tbody></table></div>` : '<div class="empty">لا توجد أحداث إدارة مسجلة بعد.</div>';
}

function renderPlatformDirectory(){
  const stats = $("platformDirectoryStats");
  const panel = $("platformDirectoryList");
  if(!stats || !panel || !isPlatformAdmin()) return;
  if(!platformDirectoryData){
    stats.innerHTML = '<div class="empty">تعذر تحميل دليل المنصة. اضغط تحديث للمحاولة مرة أخرى.</div>';
    panel.innerHTML = "";
    return;
  }
  const tenants = platformDirectoryData.tenants || [];
  const customers = tenants.filter(item => item.tenant_id !== "legacy");
  const users = Number(platformDirectoryData.user_count || 0);
  const offices = Number(platformDirectoryData.office_count || 0);
  const usageGroups = Number(platformDirectoryData.overview?.usage_group_count || 0);
  stats.innerHTML = `
    <div class="usage-total"><span>مساحات العملاء</span><strong>${customers.length.toLocaleString("en-US")}</strong></div>
    <div class="usage-total"><span>حسابات المستخدمين</span><strong>${users.toLocaleString("en-US")}</strong></div>
    <div class="usage-total"><span>المكاتب المسجلة</span><strong>${offices.toLocaleString("en-US")}</strong></div>
    <div class="usage-total"><span>مجموعات استهلاك ${esc(platformDirectoryData.overview?.usage_month || "")}</span><strong>${usageGroups.toLocaleString("en-US")}</strong></div>`;
  panel.innerHTML = tenants.map(tenant => {
    const id = String(tenant.tenant_id || "");
    const isPlatform = id === "legacy";
    const tenantUsers = tenant.users || [];
    const tenantOffices = tenant.offices || [];
    const status = String(tenant.status || "unknown");
    const nextStatus = status === "active" ? "suspended" : "active";
    return `<article class="dcard mt-10">
      <div class="toolbar toolbar--responsive">
        <div><h3>${esc(tenant.name || id)} ${isPlatform ? '<span class="pill on">إدارة المنصة</span>' : ""}</h3>
          <div class="hint" dir="ltr">${esc(id)}</div>
          <div class="pct">الحالة: ${status === "active" ? "نشط" : status === "suspended" ? "موقوف" : esc(status)} | المستخدمون: ${Number(tenant.user_count || tenantUsers.length).toLocaleString("en-US")} | المكاتب: ${Number(tenant.office_count || tenantOffices.length).toLocaleString("en-US")}</div>
          <div class="pct">تاريخ الإنشاء: ${esc(tenant.created_at || "—")} | تفعيل الباقة: ${esc(tenant.first_package_activation_at || "—")} | حالة التجربة: ${esc(tenant.trial_status || "غير محدد")} | تنتهي: ${esc(tenant.trial_expires_at || "—")} | أول اشتراك مدفوع: ${esc(tenant.first_paid_at || "—")} | زمن التحول بالثواني: ${tenant.conversion_velocity_seconds == null ? "—" : Number(tenant.conversion_velocity_seconds).toLocaleString("en-US")}</div>
        </div>
        ${!isPlatform ? `<button class="${nextStatus === "suspended" ? "danger" : "secondary"}" type="button" data-platform-tenant-status="${esc(id)}" data-next-status="${nextStatus}">${nextStatus === "suspended" ? "إيقاف الحساب" : "إعادة تفعيل الحساب"}</button>` : ""}
      </div>
      <details class="mt-8"><summary class="pct cursor-pointer">المستخدمون (${tenantUsers.length})</summary>
        ${tenantUsers.length ? tenantUsers.map(user => `<div class="pct row row--spread-wrap"><span>${esc(user.email)} — ${esc(user.role)}</span><span class="pill">${esc(user.status)}</span></div>`).join("") : '<div class="empty">لا توجد حسابات مستخدمين مسجلة.</div>'}
      </details>
      <details class="mt-8"><summary class="pct cursor-pointer">المكاتب (${tenantOffices.length})</summary>
        ${tenantOffices.length ? tenantOffices.map(office => { const active = Number(office.is_active ?? 1) === 1; const reserved = office.slug === "platform_compliance"; const action = active ? "cancelled" : "active"; return '<div class="pct row row--spread-wrap"><div><strong>'+esc(office.specialty)+'</strong> <span class="hint" dir="ltr">'+esc(office.slug)+'</span><div class="hint" dir="ltr">'+esc(office.provider || "—")+' / '+esc(office.model || "—")+'</div><span class="pill '+(active ? "on" : "off")+'">'+(active ? "اشتراك مفعّل" : "الاشتراك ملغي")+'</span></div>'+(reserved ? '<span class="hint">مكتب داخلي محجوز</span>' : '<button type="button" class="'+(active ? "danger" : "secondary")+'" data-platform-office-subscription="'+esc(id)+'" data-office-id="'+Number(office.office_id || office.id)+'" data-next-status="'+action+'">'+(active ? "إلغاء الاشتراك" : "إعادة التفعيل")+'</button>')+'</div>'; }).join("") : '<div class="empty">لا توجد مكاتب مسجلة في هذه المساحة.</div>'}
      </details>
    </article>`;
  }).join("") || '<div class="empty">لا توجد حسابات مسجلة حتى الآن.</div>';
}


function renderPlatformUsage(){
  const panel = $("platformUsageSummary");
  if(!panel || !isPlatformAdmin()) return;
  const month = $("usageMonth")?.value || new Date().toISOString().slice(0,7);
  const encodedMonth = encodeURIComponent(month);
  const link = $("usageArchiveLink");
  if(link) link.href = "/api/admin/usage/monthly-export?month=" + encodedMonth;
  const complianceLink = $("complianceArchiveLink");
  if(complianceLink) complianceLink.href = "/api/admin/compliance/monthly-export?month=" + encodedMonth;
  const data = platformUsageData;
  if(!data || data.month !== month){
    panel.innerHTML = '<div class="empty">اضغط تحديث لعرض بيانات الشهر المحدد.</div>';
    return;
  }
  const number = value => Number(value || 0).toLocaleString("en-US");
  const money = value => value == null ? "غير متاحة" : Number(value).toFixed(6) + " $";
  const chart = (title, rows) => {
    const width=760, height=230, left=54, right=18, top=18, bottom=38;
    const values=rows.flatMap(row=>[Number(row.platform_total_units||0),Number(row.customers_total_units||0)]);
    const max=Math.max(1,...values);
    const allZero=values.length>0 && values.every(value=>value===0);
    const x=i=>left+(rows.length<=1?0:i*(width-left-right)/(rows.length-1));
    const y=v=>top+(height-top-bottom)*(1-v/max);
    const points=key=>rows.map((row,i)=>x(i).toFixed(1)+","+y(row[key]||0).toFixed(1)).join(" ");
    const indices=rows.length?[0,Math.floor((rows.length-1)/2),rows.length-1]:[];
    return '<section class="usage-chart-card"><h4>'+title+'</h4>'+
      '<div class="usage-chart-legend"><span class="usage-legend-platform">المنصة</span><span class="usage-legend-customers">إجمالي العملاء</span></div>'+
      '<div class="usage-chart-scroll"><svg class="usage-line-chart" viewBox="0 0 '+width+' '+height+'" role="img" aria-label="'+title+'">'+
      '<line class="usage-chart-axis" x1="'+left+'" y1="'+top+'" x2="'+left+'" y2="'+(height-bottom)+'"/>'+
      '<line class="usage-chart-axis" x1="'+left+'" y1="'+(height-bottom)+'" x2="'+(width-right)+'" y2="'+(height-bottom)+'"/>'+
      '<polyline class="usage-line-platform" points="'+points("platform_total_units")+'"/>'+
      '<polyline class="usage-line-customers" points="'+points("customers_total_units")+'"/>'+
      '<text class="usage-chart-tick" x="8" y="'+(top+4)+'">'+number(max)+'</text>'+
      '<text class="usage-chart-tick" x="8" y="'+(height-bottom)+'">0</text>'+
      indices.map(i=>'<text class="usage-chart-label" text-anchor="middle" x="'+x(i)+'" y="'+(height-10)+'">'+rows[i].period+'</text>').join("")+
      '</svg></div><p class="hint">'+(allZero?'لا يوجد استهلاك مسجل في هذه الفترة؛ الخط ثابت عند الصفر. ':'')+'إجمالي الإدخال والإخراج من توكنز المزوّد، وليس وحدات Mintora.</p></section>';
  };
  const customers=data.customers||[], daily=data.daily||[], monthly=data.monthly||[];
  const totalInput=customers.reduce((sum,row)=>sum+Number(row.input_units||0),0);
  const totalOutput=customers.reduce((sum,row)=>sum+Number(row.output_units||0),0);
  panel.innerHTML =
    '<div class="usage-totals">'+
      '<div class="usage-total"><span>إجمالي إدخال العملاء خلال الشهر</span><strong>'+number(totalInput)+'</strong></div>'+
      '<div class="usage-total"><span>إجمالي إخراج العملاء خلال الشهر</span><strong>'+number(totalOutput)+'</strong></div>'+
      '<div class="usage-total"><span>عدد حسابات العملاء المستهلكة</span><strong>'+number(customers.length)+'</strong></div>'+
    '</div><div class="usage-charts-grid">'+
      chart("الاستهلاك اليومي — "+month,daily)+chart("الاستهلاك الشهري — آخر 12 شهرًا",monthly)+
    '</div><section class="usage-customer-review"><h4>مراجعة استهلاك العملاء — '+month+'</h4>'+
    (customers.length?
      '<div class="table-scroll"><table class="usage-table"><thead><tr><th>العميل</th><th>إجمالي الإدخال</th><th>إجمالي الإخراج</th><th>تكلفة المزوّد التقديرية ($)</th><th>خصم العميل (وحدات Mintora)</th><th>عدد الطلبات</th><th>حالة التسعير</th></tr></thead><tbody>'+
      customers.map(row=>'<tr><td><strong>'+esc(row.tenant_name||row.tenant_id)+'</strong><div class="usage-tenant-id" dir="ltr">'+esc(row.tenant_id)+'</div></td><td>'+number(row.input_units)+'</td><td>'+number(row.output_units)+'</td><td dir="ltr">'+money(row.estimated_cost)+'</td><td>'+(row.mintora_total_units==null?"غير متاحة":number(row.mintora_total_units))+'</td><td>'+number(row.call_count)+'</td><td>'+
        ("تكلفة المزوّد: "+(row.cost_status==="complete"?"مكتملة":row.cost_status==="partial"?"جزئية":"غير متاحة")+" — خصم العميل: "+(row.mintora_status==="complete"?"مكتمل":row.mintora_status==="partial"?"جزئي":"غير متاح"))+
      '</td></tr>').join("")+
      '</tbody></table></div>':
      '<div class="empty">لا يوجد استهلاك فعلي مسجل للعملاء خلال هذا الشهر.</div>')+
    '<p class="hint">الجدول يعرض استهلاك العملاء الفعلي فقط ويستبعد المحاكاة. التكلفة بالدولار هي تكلفة المزوّد التقديرية، وخصم العميل معروض منفصلًا بوحدات Mintora. أي قيمة غير موثقة تظهر كغير متاحة ولا تُعامل كصفر.</p></section>';
}


function renderWalletPolicy(){
  const current = $("walletPolicyCurrent");
  const action = $("walletPolicyCustomerAction");
  const adminPanel = $("walletPolicyAdmin");
  const proposalsPanel = $("walletPolicyProposals");
  if(!current || !action || !adminPanel) return;
  const data = walletPolicyData || {};
  const policy = data.policy || {};
  const renderPriceSnapshot = (rows, previousRows = []) => {
    const previous = new Map((previousRows || []).map(row => [row.model, row]));
    const change = (before, after) => {
      if(before === undefined || before === null) return "لا توجد لقطة سابقة";
      if(Number(before) === 0) return Number(after) === 0 ? "دون تغيير" : "ارتفاع من سعر صفر";
      const delta = ((Number(after) - Number(before)) / Number(before)) * 100;
      return (delta > 0 ? "+" : "") + delta.toFixed(2) + "%";
    };
    return (rows || []).map(row => {
      const old = previous.get(row.model) || {};
      const price = value => Number(value || 0).toLocaleString("en-US", {maximumFractionDigits:6});
      const sourceLabel = row.source === "platform_admin_manual_rate" ? "تعريفة يدوية اعتمدتها المنصة" : "مرجع OpenRouter الحي";
      return `<div class="wallet-policy-meta"><code dir="ltr">${esc(row.model)}</code><span class="hint">${sourceLabel}</span><span class="hint">الإدخال: ${old.prompt_usd_per_million === undefined ? "—" : "$" + price(old.prompt_usd_per_million)} ← ${price(row.prompt_usd_per_million)}/مليون (${change(old.prompt_usd_per_million,row.prompt_usd_per_million)})</span><span class="hint">الإخراج: ${old.completion_usd_per_million === undefined ? "—" : "$" + price(old.completion_usd_per_million)} ← ${price(row.completion_usd_per_million)}/مليون (${change(old.completion_usd_per_million,row.completion_usd_per_million)})</span></div>`;
    }).join("");
  };
  current.innerHTML = policy.configured
    ? `<div class="wallet-policy-current">
        <div class="wallet-policy-meta"><span class="pill">الإصدار ${Number(policy.version || 0)}</span><span class="pill">${esc(policy.status || "active")}</span><span class="hint">اعتماد: ${esc(policy.approved_at || "—")}</span></div>
        <h4>${esc(policy.title || "سياسة تجارية معتمدة")}</h4>
        <p>${esc(policy.summary || "")}</p>
        <p class="hint">الموديلات المتأثرة: ${(policy.affected_models || []).map(esc).join("، ") || "غير محدد"}.</p>
        <p class="hint">هامش الخدمة: ${policy.service_margin_percent === null || policy.service_margin_percent === undefined ? "غير محدد — لم يتم اعتماد نسبة" : Number(policy.service_margin_percent).toLocaleString("en-US") + "%"} | التحويل: ${policy.usd_to_mintora_units_rate == null ? "غير محدد" : Number(policy.usd_to_mintora_units_rate).toLocaleString("en-US") + " وحدة لكل دولار"} | طلب مجاني داخلي مبدئي لكل عميل يوميًا، مع احترام الحصة المشتركة الفعلية للمزود.</p>
        <p class="hint">لقطة الأسعار المرجعية: ${esc(policy.pricing_snapshot_at || "غير متاحة")}</p>${renderPriceSnapshot(policy.model_price_snapshot, policy.previous_model_price_snapshot)}
        <p class="hint">لا تبديل تلقائي ولا خصم تلقائي. تنفيذ الموديلات المتأثرة يظل محجوبًا حتى ربط التعريفة المعتمدة بمحرك التسعير والتسوية، حتى بعد موافقة العميل.</p>
      </div>`
    : '<div class="empty">لا توجد سياسة تجارية معتمدة بعد. الأسعار المرجعية لا تتحول إلى تعريفة Mintora قبل اعتماد المدير العام.</div>';
  if(data.acceptance_required){
    action.classList.remove("hidden");
    action.innerHTML = `<div class="wallet-policy-warning"><strong>مطلوب مراجعة وموافقة مسؤول الحساب</strong><p>${esc(policy.title || "تحديث تعريفة")} — ${esc(policy.summary || "")}</p><p class="hint">لن تبدأ مهام الموديلات المتأثرة قبل قبول إصدار السياسة ${Number(policy.version || 0)}. هذه الموافقة لا تخصم رصيدًا ولا توافق على مهمة بعينها.</p><button class="primary" id="walletPolicyAcceptBtn" type="button">أوافق على مراجعة التعريفة للإصدار الحالي</button></div>`;
  }else{
    action.classList.add("hidden");
    action.innerHTML = "";
  }
  adminPanel.classList.toggle("hidden", !data.can_submit);
  const priceEditor = $("walletPolicyPricesInput")?.closest(".field");
  if(priceEditor) priceEditor.classList.toggle("hidden", !isPlatformAdmin());
  if(proposalsPanel) proposalsPanel.classList.toggle("hidden", !data.can_manage);
  if(data.can_manage && proposalsPanel){
    const proposals = data.proposals || [];
    proposalsPanel.innerHTML = proposals.map(item => {
      const payload = item.payload || {};
      const pending = item.status === "pending_gm";
      return `<article class="wallet-policy-proposal">
        <div class="wallet-policy-meta"><span class="pill">${esc(item.status)}</span><span class="hint">تاريخ الإرسال: ${esc(item.created_at)}</span><span class="hint">مقدم الطلب: ${esc(item.created_by || "—")}</span></div>
        <h4>${esc(payload.title || "مقترح تعريفة")}</h4><p>${esc(payload.summary || "")}</p>
        <p class="hint">الموديلات: ${(payload.affected_models || []).map(esc).join("، ")}</p>
        <p class="hint">هامش الخدمة: ${payload.service_margin_percent === null || payload.service_margin_percent === undefined ? "غير محدد" : Number(payload.service_margin_percent) + "%"} | التحويل: ${payload.usd_to_mintora_units_rate == null ? "غير محدد" : Number(payload.usd_to_mintora_units_rate).toLocaleString("en-US") + " وحدة لكل دولار"}</p>
        <p class="hint">لقطة الأسعار المرجعية: ${esc(payload.pricing_snapshot_at || "غير متاحة")}</p>
        <div class="hint">مقارنة لقطة المزود السابقة بالأسعار الحالية:</div>${renderPriceSnapshot(payload.model_price_snapshot, payload.previous_model_price_snapshot)}
        ${pending ? `<div class="actions"><button class="primary" type="button" data-wallet-policy-decision="approve" data-proposal-id="${esc(item.proposal_id)}">اعتماد المدير العام</button><button class="danger" type="button" data-wallet-policy-decision="reject" data-proposal-id="${esc(item.proposal_id)}">رفض المقترح</button></div>` : ""}
      </article>`;
    }).join("") || '<div class="empty">لا توجد مقترحات تعريفة حتى الآن.</div>';
  }
}

function renderOpenRouterCatalog(){
  const list = $("openrouterCatalogList");
  const count = $("openrouterCatalogCount");
  const notice = $("openrouterCatalogNotice");
  if(!list || !count) return;
  const data = openrouterCatalogData;
  if(!data || !Array.isArray(data.models)){
    count.textContent = "غير متاح";
    list.innerHTML = '<div class="empty">تعذر تحميل الكتالوج حاليًا. جرّب تحديث الصفحة لاحقًا.</div>';
    return;
  }
  const models = data.models;
  count.textContent = models.length.toLocaleString("en-US") + " موديل نصي";
  if(notice) notice.textContent = data.execution_notice || data.pricing_notice || "";
  const query = String($("openrouterCatalogSearch")?.value || "").trim().toLowerCase();
  const filtered = models.filter(item => !query || (String(item.model || "") + " " + String(item.label || "")).toLowerCase().includes(query));
  const shown = filtered.slice(0, openrouterCatalogVisibleCount);
  list.innerHTML = shown.map(item => {
    const price = item.pricing || {};
    const fmt = value => Number(value || 0).toLocaleString("en-US", {maximumFractionDigits: 6});
    return `<article class="openrouter-model-card">
      <div class="wallet-policy-meta"><span class="pill">${isPlatformAdmin() ? (item.free ? "تكلفة المزود: صفر" : "تكلفة المزود: مدفوعة") : "تعريفة Mintora حسب الاستخدام"}</span><span class="hint">سياق ${Number(item.context_length || 0).toLocaleString("en-US")}</span></div>
      <h4>${esc(item.label || item.model)}</h4><code dir="ltr">${esc(item.model)}</code>
      <p class="hint">${esc(item.description || "لا يوجد وصف من المزود.")}</p>
      <div class="openrouter-model-prices">
        <span>إدخال / مليون<b dir="ltr">$ ${fmt(price.prompt_usd_per_million)}</b></span>
        <span>إخراج / مليون<b dir="ltr">$ ${fmt(price.completion_usd_per_million)}</b></span>
      </div>
      <p class="hint">مرجع أسعار OpenRouter الحي — ليس تعريفة Mintora. التنفيذ غير مفعّل حتى اعتماد التعريفة وربطها بمحرك التسعير والتسوية وموافقة العميل.</p>
    </article>`;
  }).join("") || '<div class="empty">لا توجد موديلات تطابق البحث.</div>';
  if(filtered.length > shown.length){
    list.insertAdjacentHTML("beforeend", `<div class="actions"><button class="secondary" id="openrouterCatalogMoreBtn" type="button">عرض المزيد — ${shown.length.toLocaleString("en-US")} من ${filtered.length.toLocaleString("en-US")}</button></div>`);
  }
}

function renderFreeModelReviewCatalog(){
  const panel = $("freeModelReviewPanel");
  const list = $("freeModelReviewList");
  const count = $("freeModelReviewCount");
  if(!panel || !list || !count) return;
  panel.classList.toggle("hidden", !isPlatformAdmin());
  if(!isPlatformAdmin()) return;
  const data = freeModelCatalogData;
  if(!data || !Array.isArray(data.models)){
    count.textContent = "غير متاح";
    list.innerHTML = '<div class="empty">تعذر تحميل كتالوج الموديلات المجانية. حدّث الصفحة للمحاولة مرة أخرى.</div>';
    return;
  }
  const query = String($("freeModelReviewSearch")?.value || "").trim().toLowerCase();
  const rows = (data.models || []).filter(item => !query || (String(item.model || "") + " " + String(item.label || "")).toLowerCase().includes(query));
  const geminiRows = (data.gemini_gift_models || []).filter(item => !query || (String(item.model || "") + " " + String(item.label || "")).toLowerCase().includes(query));
  count.textContent = (rows.length + geminiRows.length).toLocaleString("en-US") + " موديل للمراجعة";
  const openrouterHtml = rows.map(item => {
    const tier = item.mintora_tier_suggestion || "medium";
    const tierLabel = tier === "high" ? "قوي" : tier === "low" ? "ضعيف" : "متوسط";
    const units = Number(item.mintora_units_per_provider_million || 1000000);
    return '<article class="openrouter-model-card">' +
      '<div class="wallet-policy-meta"><span class="pill">OpenRouter مجاني لدى المزوّد</span><span class="pill">بانتظار مراجعة الإدارة</span></div>' +
      '<h4>' + esc(item.label || item.model) + '</h4><code dir="ltr">' + esc(item.model) + '</code>' +
      '<p class="hint">' + esc(item.description || "لا يوجد وصف متاح من المزوّد.") + '</p>' +
      '<div class="openrouter-model-prices"><span>سعر المزوّد<b>صفر — لا تُنشأ تعريفة الآن</b></span><span>سعر Mintora<b>بانتظار مراجعتك</b></span></div>' +
      '<p class="hint">التصنيف المقترح: <strong>' + tierLabel + '</strong> — ' + units.toLocaleString("en-US") + ' وحدة Mintora لكل مليون توكن من المزوّد. اقتراح للمراجعة فقط.</p>' +
    '</article>';
  }).join("");
  const geminiHtml = geminiRows.map(item => {
    const priced = item.pricing_status === "priced";
    const inputCost = item.provider_input_cost_usd_per_million;
    const outputCost = item.provider_output_cost_usd_per_million;
    return '<article class="openrouter-model-card">' +
      '<div class="wallet-policy-meta"><span class="pill">Gemini — هدية يومية مخطط لها</span><span class="pill">' + (priced ? "سعر المزوّد موثق" : "لا يوجد سعر موثق — مخفي عن العميل") + '</span></div>' +
      '<h4>' + esc(item.label || item.model) + '</h4><code dir="ltr">' + esc(item.model) + '</code>' +
      '<div class="openrouter-model-prices"><span>إدخال / مليون<b dir="ltr">' + (priced ? "$ " + Number(inputCost || 0).toFixed(4) : "غير موثق") + '</b></span><span>إخراج / مليون<b dir="ltr">' + (priced ? "$ " + Number(outputCost || 0).toFixed(4) : "غير موثق") + '</b></span></div>' +
      '<p class="hint">نظام الهدية اليومية لم يُفعّل بعد. الاستخدام خارج الهدية يتطلب التعريفة المعتادة للموديل.</p>' +
    '</article>';
  }).join("");
  list.innerHTML = '<h4>OpenRouter — الموديلات المجانية لدى المزوّد (' + rows.length + ')</h4>' + (openrouterHtml || '<div class="empty">لا توجد موديلات OpenRouter مجانية مطابقة.</div>') +
    '<h4 class="mt-10">Gemini — موديلات الهدية اليومية (' + geminiRows.length + ')</h4>' + (geminiHtml || '<div class="empty">لا توجد موديلات Gemini مطابقة.</div>');
}

function renderModelRateEditor(){
  const panel = $("modelRateEditorPanel");
  const history = $("modelRateHistory");
  if(!panel || !history) return;
  panel.classList.toggle("hidden", !isPlatformAdmin());
  if(!isPlatformAdmin()) return;
  const card = platformRateCardData;
  if(!card || !card.providers){
    history.innerHTML = '<div class="empty">تعذر تحميل بطاقة الأسعار. اضغط تحديث الأسعار.</div>';
    return;
  }
  const providerSelect = $("modelRateProvider");
  const modelSelect = $("modelRateModel");
  const providers = Object.keys(card.providers).sort();
  const currentProvider = providers.includes(providerSelect.value) ? providerSelect.value : (providers[0] || "");
  providerSelect.innerHTML = providers.map(provider => '<option value="' + esc(provider) + '">' + esc(provider) + '</option>').join("");
  providerSelect.value = currentProvider;
  const models = Object.keys(card.providers[currentProvider] || {}).sort();
  const currentModel = models.includes(modelSelect.value) ? modelSelect.value : (models[0] || "");
  modelSelect.innerHTML = models.map(model => '<option value="' + esc(model) + '">' + esc(model) + '</option>').join("");
  modelSelect.value = currentModel;
  const rows = [];
  for(const [provider, modelMap] of Object.entries(card.providers)){
    for(const [model, rates] of Object.entries(modelMap || {})){
      const latest = (rates || []).slice().sort((a,b) => String(b.effective_from).localeCompare(String(a.effective_from)))[0];
      if(latest) rows.push({provider, model, rate:latest, count:(rates || []).length});
    }
  }
  history.innerHTML = '<div class="hint">إصدار بطاقة الأسعار: <code dir="ltr">' + esc(card.version || "—") + '</code></div>' +
    '<div class="table-scroll"><table class="usage-table"><thead><tr><th>المزوّد</th><th>الموديل</th><th>إدخال / مليون</th><th>إخراج / مليون</th><th>سريان من</th><th>سجل الأسعار</th></tr></thead><tbody>' +
    rows.map(row => '<tr><td>' + esc(row.provider) + '</td><td dir="ltr">' + esc(row.model) + '</td><td dir="ltr">$ ' + esc(row.rate.input_usd_per_million) + '</td><td dir="ltr">$ ' + esc(row.rate.output_usd_per_million) + '</td><td dir="ltr">' + esc(row.rate.effective_from) + '</td><td>' + row.count + '</td></tr>').join("") +
    '</tbody></table></div>';
  fillModelRateForm();
}
function fillModelRateForm(){
  const card = platformRateCardData;
  if(!card) return;
  const provider = $("modelRateProvider").value;
  const model = $("modelRateModel").value;
  const rates = card.providers?.[provider]?.[model] || [];
  const today = new Date().toISOString().slice(0,10);
  const active = rates.find(rate => rate.effective_from <= today && (!rate.effective_to || rate.effective_to >= today))
    || rates.slice().sort((a,b) => String(b.effective_from).localeCompare(String(a.effective_from)))[0];
  $("modelRateInput").value = active?.input_usd_per_million ?? "";
  $("modelRateOutput").value = active?.output_usd_per_million ?? "";
  $("modelRateCached").value = active?.cached_input_usd_per_million ?? "";
  if(!$("modelRateEffective").value || $("modelRateEffective").value < today) $("modelRateEffective").value = today;
  $("modelRateStatus").textContent = active ? "يعرض آخر سعر مسجل للموديل." : "موديل جديد — أدخل الأسعار.";
}

function renderAll(){
  renderStats();
  renderWallet();
  renderWalletPolicy();
  renderOpenRouterCatalog();
  renderFreeModelReviewCatalog();
  renderModelRateEditor();
  renderPlatformUsage();
  renderPlatformDirectory();
  renderPlatformAdminAudit();
  renderOffices();
  renderTasks();
  renderTaskPagination();
  renderResults();
  renderLog();
  renderReviews();
  schedulePoll();
  renderHr();
}

function renderTaskPagination(){
  const button = $("loadMoreTasksBtn");
  const status = $("tasksPaginationStatus");
  if(button){
    button.hidden = !taskHasMore;
    button.disabled = taskLoadingMore;
    button.textContent = taskLoadingMore ? "جارٍ تحميل المهام..." : "عرض مهام أقدم";
  }
  if(status) status.textContent = `المهام المحمّلة: ${tasks.length}`;
}

async function loadMoreTasks(){
  if(!taskHasMore || !taskCursor || taskLoadingMore) return;
  taskLoadingMore = true;
  renderTaskPagination();
  try{
    const data = await api(`/api/tasks?limit=50&before_id=${encodeURIComponent(taskCursor)}`);
    const knownIds = new Set(tasks.map(item => String(item.id)));
    tasks = [
      ...tasks,
      ...(data.tasks || []).filter(item => !knownIds.has(String(item.id))),
    ].sort((a, b) => Number(b.id) - Number(a.id));
    taskCursor = data.next_cursor ?? null;
    taskHasMore = data.has_more === true;
    renderStats();
    renderTasks();
  }catch(error){
    notify("تعذر تحميل المهام الأقدم: " + error.message);
  }finally{
    taskLoadingMore = false;
    renderTaskPagination();
  }
}

function renderStats(){
  $("stats").textContent =
    `مكاتب: ${offices.length} | مهام: ${tasks.length} | مراجعات معلقة: ${reviews.length} | طلبات HR: ${hrRequests.length}`;
}

function renderOffices(){
  $("officeGrid").innerHTML = offices.map(o => {
    const count = tasks.filter(t => t.desk_id === o.id).length;
    const internalOffice = o.slug === "platform_compliance";
    return `<article class="dcard">
      <h3>${esc(o.specialty)} <span class="pill">#${o.id}</span>${internalOffice ? ' <span class="pill on">داخلي — الإدارة فقط</span>' : ""}</h3>
      <div class="hint">عدد المهام: ${count}</div>
      <div class="mt-6"><span class="pill on" dir="ltr">${esc(o.model || "—")}</span></div>
      <details class="mt-8"><summary class="pct cursor-pointer">فريق المكتب (${(o.agents || []).length}/8)</summary>${(o.agents || []).map(a => `<div class="pct">• ${esc(a.name)} <span dir="ltr">${esc(a.last_model || "تلقائي")}</span></div>`).join("")}</details>
      ${(toolsBy[o.slug] || []).length ? `<details class="mt-6"><summary class="pct cursor-pointer">أدوات المكتب (${toolsBy[o.slug].length})</summary>${toolsBy[o.slug].map(x => `<div class="pct">• ${esc(x.title)} - ${esc(x.desc)} ${x.available ? "✅" : `❌ مش منزّلة <span dir="ltr">${esc(x.install)}</span>`}</div>`).join("")}</details>` : ""}
      <div class="actions mt-10">
        <button class="primary" data-task-for="${o.id}">+ مهمة لهذا المكتب</button>
              ${!internalOffice && isOfficeAdmin() ? '<button class="secondary" data-edit-office="' + o.id + '">تعديل</button>' : ""}${!internalOffice && isTenantAdmin() ? '<button class="danger" data-delete-office="' + o.id + '">حذف</button>' : ""}
      </div>
    </article>`;
  }).join("") || `<div class="empty">مفيش مكاتب.</div>`;
}

function renderTasks(){
  $("tasksGrid").innerHTML = offices.map(o => {
    const mine = tasks.filter(t => t.desk_id === o.id);
    const rows = mine.map(t => `<div class="row">
        <div class="tt">${esc(t.description)}</div>
        ${files.attachments.filter(f => f.task_id === t.id).map(f => `<div class="pct">📎 ${esc(f.name)}</div>`).join("")}
        <div class="bar"><i class="progress-fill" data-progress="${Number(t.progress) || 0}"></i></div>
        <div class="pct">نسبة الإنجاز: ${Number(t.progress) || 0}%</div>
        <div class="meta">
          <span class="pill">${esc(ST[t.status] || t.status)}</span>
          ${t.stage ? `<span class="pill on">${esc(STAGE[t.stage] || t.stage)}</span>` : ""}
          <select data-task-status="${t.id}">
            ${Object.keys(ST).map(k => `<option value="${k}"${k === t.status ? " selected" : ""}>${ST[k]}</option>`).join("")}
          </select>
          <button class="secondary button-compact" data-run-task="${t.id}">▶ شغّل فريق المكتب</button>
          <button class="secondary button-compact" data-log-task="${t.id}">📜 السجل</button>
          ${isTenantAdmin() ? '<button class="danger button-compact" data-delete-task="' + t.id + '">حذف</button>' : ""}
        </div>
        ${t.stage === "published" ? `<div class="pct"><a href="#" data-goto="results">📄 النتيجة منشورة في صفحة النتائج</a></div>` : ""}
      </div>`).join("");
    return `<article class="dcard">
      <h3>${esc(o.specialty)}</h3>
      ${rows || `<div class="empty">مفيش مهام لسه.</div>`}
    </article>`;
  }).join("") || `<div class="empty">مفيش مكاتب.</div>`;
  $("tasksGrid").querySelectorAll(".progress-fill[data-progress]").forEach(el => {
    const progress = Math.max(0, Math.min(100, Number(el.dataset.progress) || 0));
    el.style.width = progress + "%";
  });
}

function renderResults(){
  const html = offices.map(o => {
    const mine = tasks.filter(t => t.desk_id === o.id && t.result);
    if(!mine.length) return "";
    const rows = mine.map(t => {
      let r = {};
      try{ r = JSON.parse(t.result_json || "{}"); }catch(_){}
      const q = r.quality || {}, mg = r.manager || {}, sup = r.supervisor || {};
      const qaStatusLabel = q.detection_status === "evaluated" ? "تم فحص مؤشرات الجودة"
        : q.detection_status === "not_sampled" ? "لم تدخل المهمة عينة الفحص"
        : "حالة فحص الجودة غير متاحة";
      const approvedForStorage = t.stage === "published" && Number(t.approved) === 1;
      const secs = (r.sections || []).map(x => `<h4 class="result-section-title">${esc(x.heading)}</h4><div class="tt pre-wrap">${esc(x.body)}</div>`).join("")
        || `<div class="tt pre-wrap">${esc(t.result)}</div>`;
      const models = Object.entries(r.models || {}).map(([k, v]) => `<span class="pill" dir="ltr">${esc(ROLE_AR[k] || k)}: ${esc(v)}</span>`).join("");
      const u = `/api/tasks/${t.id}/export`;
      const outs = files.outputs.filter(f => f.task_id === t.id).map(f => {
        const src = `/api/files/output/${f.id}`;
        const view = f.kind === "image" ? `<img class="media-fluid" src="${src}">`
          : f.kind === "video" ? `<video class="media-fluid" controls src="${src}"></video>`
          : f.kind === "audio" ? `<audio class="audio-fluid" controls src="${src}"></audio>` : "";
        return `<div class="row row--surface">
          <div class="tt">📦 <strong>${esc(f.name)}</strong> <span class="pct">(من ${esc(f.source_name)})</span></div>${view}
          <div class="actions"><a class="btn secondary" href="${src}" target="_blank" rel="noopener">↗ عرض</a><a class="btn primary" href="${src}?download=1" download>⬇ تنزيل ${esc(f.ext.toUpperCase())}</a></div></div>`;
      }).join("");
      return `<div class="row">
        <div class="tt"><strong>${esc(r.title || t.title)}</strong>${Number(t.approved) === 0 ? ` <span class="pill">غير معتمد للتسليم</span>` : ""}</div>
        ${r.summary ? `<div class="tt">${esc(r.summary)}</div>` : ""}
        <div class="meta">${q.score != null ? `<span class="pill on">الجودة ${esc(q.score)}/100</span>` : ""}<span class="pill">${esc(qaStatusLabel)}</span>${q.hallucination_flag === true ? '<span class="pill danger">تحذير: ادعاء غير مدعوم</span>' : q.detection_status === "evaluated" ? '<span class="pill">لم يرصد المراجع هلوسة</span>' : ""}${q.critical_error === true ? '<span class="pill danger">خطأ حرج</span>' : q.detection_status === "evaluated" ? '<span class="pill">لم يرصد المراجع خطأً حرجاً</span>' : ""}<span class="pill" dir="ltr">${esc(t.published_at || "")}</span><span class="pill">${sup.approved ? "اعتماد Supervisor: ناجح" : "اعتماد Supervisor: غير مكتمل"}</span></div>
        <details><summary class="pct cursor-pointer">👁 معاينة النتيجة</summary>
          ${secs}
          ${q.evidence ? `<div class="hint mt-8">دليل مراجعة الجودة: ${esc(q.evidence)}</div>` : ""}
          ${q.issues ? `<div class="hint mt-8">ملاحظات الجودة: ${esc(q.issues)}</div>` : ""}
          ${mg.notes ? `<div class="hint mt-8">ملاحظات مدير المكتب: ${esc(mg.notes)}</div>` : ""}
          ${sup.notes ? `<div class="hint mt-8">ملاحظات Supervisor: ${esc(sup.notes)}</div>` : ""}
          <div class="meta mt-8">${models}</div>
        </details>
        ${outs}
        <div class="actions">
          <a class="btn secondary" href="${u}?format=html" target="_blank" rel="noopener">↗ فتح في تبويب</a>
          <a class="btn secondary" href="${u}?format=md&download=1" download>⬇ Markdown</a>
          <a class="btn secondary" href="${u}?format=html&download=1" download>⬇ HTML</a>
          <a class="btn secondary" href="${u}?format=json&download=1" download>⬇ JSON</a>
          <a class="btn secondary" href="${u}?format=docx&download=1" download>⬇ Word</a>
          <a class="btn secondary" href="${u}?format=pdf&download=1" download>⬇ PDF</a>
          ${approvedForStorage ? `<button class="primary" data-result-store="local" data-task-id="${t.id}">حفظ محلياً</button><button class="secondary" data-result-store="google_drive" data-task-id="${t.id}" title="يتطلب ربط Google ومنح صلاحية Drive">مزامنة Google Drive</button><button class="secondary" data-result-store="gcs" data-task-id="${t.id}" title="للمشتركين المفعّلين فقط">أرشفة Google Cloud</button>` : `<span class="hint">خيارات التخزين تتاح بعد اعتماد Supervisor.</span>`}
          <a class="btn primary" href="${u}?format=md&download=1" download>تنزيل على الهاتف</a>
        </div>
      </div>`;
    }).join("");
    return `<article class="dcard">
      <h3>${esc(o.specialty)} <span class="pill">${mine.length}</span></h3>
      <div class="actions"><a class="btn primary" href="/api/export/office/${o.id}" download>⬇ تنزيل نتائج المكتب</a></div>
      ${rows}
    </article>`;
  }).join("");
  $("resultsGrid").innerHTML = html || `<div class="empty">مفيش نتائج لسه. أول ما فريق أي مكتب يخلص مهمة هتظهر هنا.</div>`;
}

function renderLog(){
  const sel = $("logTask"), cur = sel.value;
  sel.innerHTML = `<option value="">كل المهام</option>` + tasks.map(t => `<option value="${t.id}">#${t.id} ${esc((t.title || "").slice(0, 40))}</option>`).join("");
  sel.value = cur;
  let list = logs.filter(l => !sel.value || String(l.task_id) === sel.value);
  if(sel.value) list = list.slice().reverse();
  $("logList").innerHTML = list.map(l => `<div class="row">
      <div class="meta"><span class="pill on">${esc(EVENT[l.event] || l.event)}</span><span class="pill">${esc(l.actor || "")}</span><span class="pct" dir="ltr">${esc(l.created_at)}</span><span class="pct">مهمة #${esc(l.task_id ?? "-")}</span></div>
      <div class="tt">${esc(l.detail)}</div>
    </div>`).join("") || `<div class="empty">مفيش أحداث لسه.</div>`;
}
$("logTask").addEventListener("change", renderLog);

function renderReviews(){
  const officeOptions = offices.map(o => `<option value="${o.id}">${esc(o.specialty)}</option>`).join("");
  $("reviewsList").innerHTML = reviews.map(r => `<article class="dcard mb-12">
      <h3>${esc(r.task_title)}</h3>
      <div class="hint">التخصص المقترح: ${esc(r.suggested_specialty)}</div>
      <div class="tt tt--small-spaced">${esc(r.task_description)}</div>
      <div class="hint">سبب المدير/النظام: ${esc(r.reason)}</div>
      <div class="actions mt-10 actions--stack">
        <button class="primary" data-confirm-hr="${r.id}">تأكيد عدم التصنيف وإرسالها للـ HR</button>
        <div class="flex-gap-6">
          <select id="reassign-${r.id}" class="select-flex">${officeOptions}</select>
          <button class="secondary" data-reassign="${r.id}">إعادة توجيه</button>
        </div>
      </div>
    </article>`).join("") || `<div class="empty">مفيش مهام مستنية مراجعة المدير.</div>`;
}

function renderHr(){
  const logicOptions = '<option value="">منطق عام آمن (ملف افتراضي)</option>' + officeLogicProfiles.map(profile =>
    '<option value="' + esc(profile.profile_office_id) + '">' + esc(profile.office_title) + '</option>'
  ).join("");
  $("officeFactoryPanel")?.classList.toggle("hidden", !isOfficeAdmin());
  $("officeFactoryDraftList").innerHTML = officeFactoryDrafts.map(d => {
    const profiles = d.blueprint?.profiles || [];
    return `<article class="dcard mb-12">
      <h4>${esc(d.office_title)} <span class="pill">${esc(d.status)}</span></h4>
      <div class="hint">المعرّف: ${esc(d.office_id)} · المسودة #${d.id} · ${esc(d.created_at)}</div>
      <p>${esc(d.blueprint?.logic?.purpose || "تعذر تحميل وصف المسودة.")}</p>
      <details><summary>مراجعة ملفات الأدوار والمهارات (${profiles.length}/7)</summary>
        ${profiles.map(p => `<div class="dcard mb-8"><strong>${esc(p.title)}</strong><p>${esc(p.responsibility)}</p><div class="hint">المهارات: ${(p.skills || []).map(esc).join("، ")}</div><div class="hint">الحدود: ${esc(p.boundary)}</div></div>`).join("")}
      </details>
      ${sandboxEnabled && profiles.length === 7 ? `<button class="secondary mt-10" data-factory-sandbox="${d.id}">اختبار الأدوار السبعة في Sandbox</button><div class="hint mt-8" data-factory-result="${d.id}"></div>` : ""}
      ${d.status === "draft" && profiles.length === 7 ? `<div class="hint mt-8">حالة الاختبار: ${d.sandbox_report?.passed === true ? "اجتاز الأدوار السبعة" : d.sandbox_tested_at ? "لم يجتز الاختبار؛ أعد تشغيله بعد الإصلاح" : "لم يتم الاختبار بعد"}</div><button class="primary mt-10" data-factory-approve="${d.id}" ${d.sandbox_report?.passed === true ? "" : "disabled"}>اعتماد المكتب وإنشاؤه</button>` : `<div class="hint">المكتب المعتمد: #${esc(d.approved_office_id || "")}</div>`}
    </article>`;
  }).join("") || '<div class="empty">لا توجد مسودات لمصنع المكاتب حتى الآن.</div>';
  $("hrList").innerHTML = hrRequests.map(h => `<article class="dcard mb-12">
      <h3>${esc(h.requested_specialty)}</h3>
      <div class="tt text-small">${esc(h.task_title)}</div>
      <div class="hint">${esc(h.reason)}</div>
      <div class="field"><label for="hrLogic-${h.id}">ملف منطق الوكلاء</label><select id="hrLogic-${h.id}">${logicOptions}</select></div>
      <div class="hint">اختار منطق المكتب الأقرب للتخصص؛ الاختيار يُسجل بإصدار مستقل داخل مساحة الحساب.</div>
      <div class="actions mt-10">
        <button class="primary" data-approve-hr="${h.id}">اعتماد وربط منطق المكتب</button>
      </div>
    </article>`).join("") || `<div class="empty">مفيش طلبات مستنية الموارد البشرية.</div>`;
}

// ---------- المكاتب ----------
function modelOptions(current){
  const cur = current ? current.provider + "|" + current.model : "";
  const list = catalog.slice();
  if(current && current.model && !list.some(m => m.provider + "|" + m.model === cur)){
    list.push({provider: current.provider, model: current.model, label: current.model, free: false});
  }
  return `<option value="">تلقائي حسب التخصص</option>` + list.map(m => {
    const v = m.provider + "|" + m.model;
    return `<option value="${esc(v)}"${v === cur ? " selected" : ""}>${esc(m.label)}${m.free ? " (مجاني)" : ""}</option>`;
  }).join("");
}

function openOfficeModal(office){
  $("officeModalTitle").textContent = office ? "تعديل المكتب" : "إضافة مكتب";
  $("officeId").value = office ? office.id : "";
  $("officeName").value = office ? office.specialty : "";
  $("officeModel").innerHTML = modelOptions(office);
  $("officeModal").classList.add("show");
  $("officeName").focus();
}

$("addOfficeBtn").addEventListener("click", () => openOfficeModal(null));

$("saveOfficeBtn").addEventListener("click", async () => {
  const name = $("officeName").value.trim();
  const id = $("officeId").value;
  if(!name){ notify("اكتب اسم التخصص أولاً."); return; }
  try{
    const payload = {specialty: name};
    const picked = $("officeModel").value;
    if(picked){
      const [provider, ...rest] = picked.split("|");
      payload.provider = provider;
      payload.model = rest.join("|");
    }
    if(id){
      await api(`/api/offices/${id}`, {method:"PUT", body: JSON.stringify(payload)});
    }else{
      await api("/api/offices", {method:"POST", body: JSON.stringify(payload)});
    }
    $("officeModal").classList.remove("show");
    notify("تم حفظ المكتب.");
    loadAll();
  }catch(e){ notify(e.message); }
});

$("officeGrid").addEventListener("click", async e => {
  const edit = e.target.closest("[data-edit-office]");
  const del = e.target.closest("[data-delete-office]");
  if(edit){
    const o = offices.find(x => x.id === Number(edit.dataset.editOffice));
    if(o) openOfficeModal(o);
  }
  if(del){
    if(!confirm("تمسح المكتب ده؟")) return;
    try{
      await api(`/api/offices/${del.dataset.deleteOffice}`, {method:"DELETE"});
      notify("تم حذف المكتب.");
      loadAll();
    }catch(err){ notify(err.message); }
  }
});

// ---------- المهام ----------
function renderTaskModelOptions(preferredModel = ""){
  const provider = $("providerSelect").value;
  const options = provider === "openrouter"
    ? (openrouterCatalogData?.models || [])
    : catalog.filter(item => item.provider === provider);
  $("modelSelect").innerHTML = options.map(item =>
    `<option value="${esc(item.model)}">${esc(item.label || item.model)}${item.pricing_status === "provider_reference_only" ? " — سعر المزود مرجعي فقط" : item.pricing_status === "unpriced_model" ? " — غير مسعّر في Mintora" : ""}${item.supports_file_upload === false ? " — نص فقط" : ""}</option>`
  ).join("");
  if(preferredModel && options.some(item => item.model === preferredModel)){
    $("modelSelect").value = preferredModel;
  }else if(options.length){
    const defaultModel = options.find(item => item.default);
    $("modelSelect").value = defaultModel ? defaultModel.model : options[0].model;
  }
}

function syncTaskModelFromTarget(){
  const deskId = $("taskDesk").value;
  let office = offices.find(item => Number(item.id) === Number(deskId));
  if(!office && $("taskSkill").value){
    const selectedSkill = skills.find(item => item.id === $("taskSkill").value);
    if(selectedSkill) office = offices.find(item => item.slug === selectedSkill.office || item.specialty === selectedSkill.office);
  }
  $("providerSelect").value = office?.provider || "gemini";
  renderTaskModelOptions(office?.model || "");
}

function openTaskModal(deskId = ""){
  $("taskText").value = "";
  $("taskFiles").value = "";
  $("taskSkill").innerHTML = `<option value="">بدون</option>` + skills.map(k => `<option value="${esc(k.id)}">${esc(k.title)}</option>`).join("");
  $("taskResult").textContent = "";
  $("taskDesk").innerHTML =
    `<option value="">يوجّه المدير تلقائياً</option>` +
    offices.map(o => `<option value="${o.id}">${esc(o.specialty)} (#${o.id})</option>`).join("");
  $("taskDesk").value = deskId;
  syncTaskModelFromTarget();
  $("taskModal").classList.add("show");
  $("taskText").focus();
}

$("providerSelect").addEventListener("change", () => renderTaskModelOptions());
$("taskDesk").addEventListener("change", syncTaskModelFromTarget);
$("taskSkill").addEventListener("change", () => {
  if(!$("taskDesk").value) syncTaskModelFromTarget();
});

$("newTaskBtn").addEventListener("click", () => openTaskModal(""));

$("officeGrid").addEventListener("click", e => {
  const btn = e.target.closest("[data-task-for]");
  if(btn) openTaskModal(btn.dataset.taskFor);
});

$("sendTaskBtn").addEventListener("click", async () => {
  const text = $("taskText").value.trim();
  const picked = $("taskFiles").files;
  const skill = $("taskSkill").value;
  if(!text && !picked.length){ notify("اكتب المهمة أو ارفع ملف."); return; }
  const btn = $("sendTaskBtn");
  btn.disabled = true;
  $("taskResult").textContent = "المدير بيحلل المهمة...";
  const deskId = $("taskDesk").value;
  try{
    let attachment_ids = [];
    if(picked.length){
      $("taskResult").textContent = "برفع الملفات...";
      const fd = new FormData();
      Array.from(picked).forEach(f => fd.append("files", f));
      const r = await fetch("/api/upload", {method: "POST", body: fd, credentials:"same-origin", headers: csrfToken ? {"X-CSRF-Token": csrfToken} : {}});
      const u = await r.json().catch(() => ({}));
      if(!r.ok) throw new Error(u.error || ("فشل الرفع HTTP " + r.status));
      attachment_ids = u.files.map(f => f.id);
      if(u.errors && u.errors.length) notify(u.errors.join(" | "));
      $("taskResult").textContent = "المدير بيحلل المهمة...";
    }
    const preflightDescription = text || "مهمة على الملفات المرفقة";
    const preflight = await api("/api/wallet/preflight", {
      method: "POST",
      body: JSON.stringify({
        description: preflightDescription,
        provider: $("providerSelect").value,
        model: $("modelSelect").value,
        desk_id: deskId ? Number(deskId) : null,
        skill: skill || null,
      }),
    });
    let walletQuoteId = null;
    if(preflight.enabled){
      const estimate = preflight.estimate || {};
      const estimateText = [
        "تنبيه المحفظة قبل بدء المهمة:",
        "الموديل: " + estimate.provider + " / " + estimate.model,
        "عدد الاستدعاءات التقديري: " + Number(estimate.estimated_calls || 0),
        "توكنز الإدخال التقديرية: " + Number(estimate.estimated_input_tokens || 0).toLocaleString("en-US"),
        "توكنز الإخراج التقديرية: " + Number(estimate.estimated_output_tokens || 0).toLocaleString("en-US"),
        "تكلفة المزود التقديرية: " + (estimate.provider_total_cost_usd == null ? "غير متاحة" : Number(estimate.provider_total_cost_usd).toFixed(8) + " USD"),
        "وحدات Mintora المطلوبة تقديرياً: " + (estimate.mintora_total_units == null ? "غير متاحة" : Number(estimate.mintora_total_units).toLocaleString("en-US")),
        (preflight.balance_label || "الرصيد المتاح:") + ": " + Number(preflight.balance || 0).toLocaleString("en-US") + " " + (preflight.balance_unit || ""),
        "المتبقي بعد التقدير: " + (preflight.remaining_after_estimate == null ? "غير متاح" : Number(preflight.remaining_after_estimate).toLocaleString("en-US") + " " + (preflight.balance_unit || "")),
        "استهلاك التوكنز المحجوز اليوم: " + Number(preflight.used_tokens_today || 0).toLocaleString("en-US"),
        "المتاح من حد اليوم: " + Number(preflight.available_tokens || 0).toLocaleString("en-US") + " توكنز",
        estimate.estimate_disclaimer || "التقدير غير نهائي.",
      ].join("\n");
      $("taskResult").textContent = estimateText;
      if(!preflight.can_start) throw new Error("الرصيد التجريبي لا يكفي للتقدير أو أن سعر الموديل غير متاح. لم تبدأ المهمة.");
      if(!window.confirm(estimateText + "\n\nهل توافق على بدء المهمة بهذا التقدير؟")){
        await api("/api/wallet/preflight/confirm", {
          method: "POST",
          body: JSON.stringify({quote_id: preflight.quote_id, accepted: false}),
        }).catch(() => {});
        $("taskResult").textContent = "تم إلغاء المهمة قبل بدء أي استدعاء للذكاء الاصطناعي.";
        return;
      }
      await api("/api/wallet/preflight/confirm", {
        method: "POST",
        body: JSON.stringify({quote_id: preflight.quote_id, accepted: true}),
      });
      walletQuoteId = preflight.quote_id;
    }
    if(deskId || skill){
      await api("/api/tasks", {
        method: "POST",
        body: JSON.stringify({description: preflightDescription, desk_id: deskId ? Number(deskId) : null, attachment_ids, skill: skill || null, provider: $("providerSelect").value, model: $("modelSelect").value, wallet_quote_id: walletQuoteId}),
      });
      $("taskModal").classList.remove("show");
      notify("اتبعتت المهمة للمكتب مباشرة.");
    }else{
      const data = await api("/api/manager/route", {
        method: "POST",
        body: JSON.stringify({task: preflightDescription, provider: $("providerSelect").value, model: $("modelSelect").value, attachment_ids, wallet_quote_id: walletQuoteId}),
      });
      $("taskModal").classList.remove("show");
      if(data.desk_id){
        notify("المهمة اتوجّهت للمكتب المناسب وفريقه بدأ الشغل.");
      }else if(data.routed_to_hr){
        notify("مفيش مكتب مناسب، فاترفع طلب تلقائي للموارد البشرية.");
        switchPage("hr");
      }else{
        notify("المهمة مش مطابقة لأي مكتب، وطلعت لمراجعة المدير.");
        switchPage("reviews");
      }
    }
    loadAll();
  }catch(e){
    $("taskResult").textContent = "حصل خطأ: " + e.message;
  }finally{
    btn.disabled = false;
  }
});

$("tasksGrid").addEventListener("change", async e => {
  const sel = e.target.closest("select[data-task-status]");
  if(!sel) return;
  try{
    await api(`/api/tasks/${sel.dataset.taskStatus}/status`, {method:"POST", body: JSON.stringify({status: sel.value})});
    notify("اتحدّثت حالة المهمة.");
  }catch(err){ notify(err.message); }
  loadAll();
});

$("tasksGrid").addEventListener("click", async e => {
  const run = e.target.closest("[data-run-task]");
  const lg = e.target.closest("[data-log-task]");
  const go = e.target.closest("[data-goto]");
  if(go){ e.preventDefault(); switchPage(go.dataset.goto); return; }
  if(lg){ switchPage("log"); $("logTask").value = lg.dataset.logTask; renderLog(); return; }
  if(run){
    run.disabled = true;
    try{
      const existingTask = tasks.find(item => Number(item.id) === Number(run.dataset.runTask));
      if(!existingTask) throw new Error("المهمة غير موجودة في القائمة الحالية.");
      const preflight = await api("/api/wallet/preflight", {
        method:"POST",
        body:JSON.stringify({description:existingTask.description, desk_id:existingTask.desk_id, provider:existingTask.provider, model:existingTask.model}),
      });
      let walletQuoteId = null;
      if(preflight.enabled){
        const estimate = preflight.estimate || {};
        const summary = "تقدير المحفظة قبل إعادة التشغيل:\n"
          + "الموديل: " + estimate.provider + " / " + estimate.model + "\n"
          + "الاستهلاك المتوقع: " + Number(estimate.mintora_total_units || 0).toLocaleString("en-US") + " وحدة Mintora\n"
          + "التكلفة التقديرية: " + (estimate.provider_total_cost_usd == null ? "غير متاحة" : Number(estimate.provider_total_cost_usd).toFixed(8) + " USD") + "\n"
          + (preflight.balance_label || "الرصيد المتاح") + ": " + Number(preflight.balance || 0).toLocaleString("en-US") + " " + (preflight.balance_unit || "") + "\n"
          + "المتبقي المتوقع: " + (preflight.remaining_after_estimate == null ? "غير متاح" : Number(preflight.remaining_after_estimate).toLocaleString("en-US") + " " + (preflight.balance_unit || "")) + "\n"
          + "استهلاك اليوم المحجوز: " + Number(preflight.used_tokens_today || 0).toLocaleString("en-US") + " توكنز\n"
          + (estimate.estimate_disclaimer || "تقدير غير نهائي.");
        if(!preflight.can_start) throw new Error("الرصيد التجريبي لا يكفي أو أن سعر الموديل غير متاح. لم تبدأ إعادة التشغيل.");
        if(!window.confirm(summary + "\n\nهل توافق على إعادة تشغيل المهمة؟")){
          await api("/api/wallet/preflight/confirm", {method:"POST",body:JSON.stringify({quote_id:preflight.quote_id,accepted:false})}).catch(() => {});
          return;
        }
        await api("/api/wallet/preflight/confirm", {method:"POST",body:JSON.stringify({quote_id:preflight.quote_id,accepted:true})});
        walletQuoteId = preflight.quote_id;
      }
      await api(`/api/tasks/${run.dataset.runTask}/run`, {
        method:"POST", body: JSON.stringify({wallet_quote_id:walletQuoteId}),
      });
      notify("فريق المكتب بدأ الشغل، تابع التقدم من هنا أو من سجل التشغيل.");
    }catch(err){ notify(err.message); }
    loadAll();
    return;
  }
  const del = e.target.closest("[data-delete-task]");
  if(!del) return;
  if(!confirm("تمسح المهمة؟")) return;
  try{
    await api(`/api/tasks/${del.dataset.deleteTask}`, {method:"DELETE"});
    notify("اتمسحت المهمة.");
  }catch(err){ notify(err.message); }
  loadAll();
});

$("resultsGrid").addEventListener("click", async e => {
  const btn = e.target.closest("[data-result-store]");
  if(!btn) return;
  const taskId = btn.dataset.taskId;
  const action = btn.dataset.resultStore;
  btn.disabled = true;
  try{
    const result = await api(`/api/tasks/${taskId}/storage`, {
      method:"POST", body: JSON.stringify({action, format:"md"}),
    });
    if(action === "local"){
      notify("تم حفظ النتيجة محلياً داخل مساحة العميل.");
      await loadAll();
      await loadRbacPendingUsers();
    }else{
      notify(action === "google_drive" ? "تمت مزامنة النتيجة مع Google Drive." : "تمت أرشفة النتيجة في Google Cloud Storage.");
    }
    if(result.uri) console.info("MINTORA_RESULT_STORAGE", {provider:result.provider, uri:result.uri});
  }catch(err){ notify(err.message); }
  finally{ btn.disabled = false; }
});

// ---------- مراجعة المدير ----------
$("reviewsList").addEventListener("click", async e => {
  const hrBtn = e.target.closest("[data-confirm-hr]");
  const reBtn = e.target.closest("[data-reassign]");
  try{
    if(hrBtn){
      await api(`/api/manager/reviews/${hrBtn.dataset.confirmHr}/confirm`, {
        method:"POST", body: JSON.stringify({confirm: true}),
      });
      notify("اتبعتت للموارد البشرية.");
    }
    if(reBtn){
      const id = reBtn.dataset.reassign;
      const deskId = $("reassign-" + id).value;
      await api(`/api/manager/reviews/${id}/confirm`, {
        method:"POST", body: JSON.stringify({confirm: false, desk_id: Number(deskId)}),
      });
      notify("المهمة اتحولت للمكتب.");
    }
  }catch(err){ notify(err.message); }
  loadAll();
});

// ---------- مصنع المكاتب الذكي ----------
$("officeFactoryCreateBtn").addEventListener("click", async () => {
  const lines = id => $(id).value.split(/\r?\n|,/).map(x => x.trim()).filter(Boolean);
  const status = $("officeFactoryStatus");
  status.textContent = "جاري إنشاء المسودة والتحقق من الأدوار السبعة...";
  try{
    const result = await api("/api/office-factory/drafts", {
      method:"POST",
      body: JSON.stringify({
        office_title: $("factoryOfficeTitle").value,
        office_id: $("factoryOfficeId").value,
        purpose: $("factoryPurpose").value,
        task_types: lines("factoryTasks"),
        boundaries: lines("factoryBoundaries"),
      }),
    });
    status.textContent = "اتعملت مسودة #" + result.draft_id + " بسبعة أدوار. راجعها ثم اعتمدها من قائمة المسودات.";
    officeFactoryDrafts.unshift({id:result.draft_id,office_id:result.office_id,office_title:result.office_title,status:"draft",created_at:"الآن",blueprint:result.blueprint});
    renderHr();
  }catch(err){ status.textContent = err.message; }
});
$("officeFactoryDraftList").addEventListener("click", async e => {
  const sandboxBtn = e.target.closest("[data-factory-sandbox]");
  if(sandboxBtn){
    const draftId = sandboxBtn.dataset.factorySandbox;
    const resultBox = $("officeFactoryDraftList").querySelector(`[data-factory-result="${draftId}"]`);
    sandboxBtn.disabled = true;
    if(resultBox) resultBox.textContent = "جاري اختبار الأدوار السبعة داخل البيئة المعزولة...";
    try{
      const response = await api(`/api/office-factory/drafts/${draftId}/sandbox-test`, {method:"POST", body:JSON.stringify({})});
      const report = response.report || {};
      if(resultBox) resultBox.innerHTML = `<strong>${report.passed ? "نجح اختبار المكتب بالكامل" : "الاختبار كشف إخفاقات"}</strong> — ${esc(report.passed_roles)}/7 أدوار ناجحة، ${esc(report.failed_roles)} إخفاقات. لا اتصالات خارجية ولا تغييرات على حالة المكتب.<ul>${(report.results || []).map(item => `<li>${esc(item.role)}: ${item.passed ? "نجح" : "فشل"} ${esc(item.error || "")}</li>`).join("")}</ul>`;
      const approveButton = $("officeFactoryDraftList").querySelector(`[data-factory-approve="${draftId}"]`);
      if(approveButton) approveButton.disabled = report.passed !== true;
    }catch(err){
      if(resultBox) resultBox.textContent = err.message;
    }finally{ sandboxBtn.disabled = false; }
    return;
  }
  const btn = e.target.closest("[data-factory-approve]");
  if(!btn) return;
  if(!confirm("اعتماد هذه المسودة وإنشاء المكتب وربط ملفات الأدوار السبعة؟")) return;
  btn.disabled = true;
  try{
    await api("/api/office-factory/drafts/" + btn.dataset.factoryApprove + "/approve", {
      method:"POST", body: JSON.stringify({confirm:true}),
    });
    notify("تم اعتماد المكتب وإنشاؤه وربط ملفاته السبعة. المكتب جاهز لاستقبال المهام.");
  }catch(err){ notify(err.message); }
  loadAll();
});

// ---------- الموارد البشرية ----------
$("hrList").addEventListener("click", async e => {
  const btn = e.target.closest("[data-approve-hr]");
  if(!btn) return;
  try{
    const selectedLogic = $("hrLogic-" + btn.dataset.approveHr);
    const profile_office_id = selectedLogic ? selectedLogic.value : "";
    await api(`/api/hr/requests/${btn.dataset.approveHr}/approve`, {
      method:"POST", body: JSON.stringify({profile_office_id}),
    });
    notify(profile_office_id ? "اتعتمد المكتب واتربط بملف المنطق المختار." : "اتعتمد المكتب بالمنطق العام الآمن.");
  }catch(err){ notify(err.message); }
  loadAll();
});

// ---------- التنقل والدخول ----------
async function loadVoice(){ try{ $("voiceText").value = (await api("/api/voice")).text || ""; }catch(_){} }
$("saveVoiceBtn").addEventListener("click", async () => {
  try{ const r = await api("/api/voice", {method:"POST", body: JSON.stringify({text: $("voiceText").value})}); notify("اتحفظ أسلوبك (" + r.chars + " حرف)."); }
  catch(e){ notify(e.message); }
});


let imageStudioModels = [];
let pendingImageQuote = null;
function selectedImageModel(){
  const [provider, ...rest] = ($("imageModel")?.value || "").split("|");
  return {provider, model: rest.join("|")};
}
function renderImageModelPrice(){
  const picked = selectedImageModel();
  const item = imageStudioModels.find(row => row.provider === picked.provider && row.model === picked.model);
  if(!item){ $("imageModelPrice").textContent = "لا يوجد موديل صور متاح بسعر موثق."; return; }
  const resolution = $("imageResolution");
  if(item.resolutions && item.resolutions.length){
    resolution.disabled = false;
    const current = resolution.value;
    resolution.innerHTML = item.resolutions.map(value => '<option value="' + esc(value) + '">' + esc(value) + '</option>').join("");
    resolution.value = item.resolutions.includes(current) ? current : item.resolutions[0];
  }else{
    resolution.disabled = true;
    resolution.value = "1K";
  }
  const aspect = $("imageAspectRatio");
  if(item.aspect_ratios && item.aspect_ratios.length){
    aspect.disabled = false;
    const currentAspect = aspect.value;
    aspect.innerHTML = item.aspect_ratios.map(value => '<option value="' + esc(value) + '">' + esc(value) + '</option>').join("");
    aspect.value = item.aspect_ratios.includes(currentAspect) ? currentAspect : item.aspect_ratios[0];
  }else{
    aspect.disabled = item.supports_aspect_ratio === false;
  }
  const providerCost = Number((item.estimated_cost_usd_by_resolution || {})[resolution.value] || item.estimated_cost_usd || 0);
  const customerCost = providerCost * 1.2;
  $("imageModelPrice").textContent =
    (item.free ? "تكلفة المزود: صفر (تظل الحصة خاضعة لقيودها)." : "تكلفة المزود التقديرية للصورة: $" + providerCost.toFixed(5)) +
    " — تقدير العميل شامل هامش 20%: $" + customerCost.toFixed(5) +
    " — " + (item.pricing_source || "سعر مرجعي") +
    (resolution.disabled ? " — الدقة يحددها الموديل تلقائيًا." : "");
}
async function loadImageStudioModels(){
  const select = $("imageModel");
  if(!select) return;
  $("imageStudioStatus").textContent = "جاري تحديث كتالوج الصور...";
  try{
    const data = await api("/api/images/models");
    imageStudioModels = data.models || [];
    select.innerHTML = imageStudioModels.map(item =>
      '<option value="' + esc(item.provider + "|" + item.model) + '">' +
      esc(item.label) + " — " + esc(item.provider.toUpperCase()) +
      (item.free ? " — مجاني من المزود" : " — $" + Number(item.estimated_cost_usd || 0).toFixed(5) + "/صورة") +
      "</option>"
    ).join("");
    if(!imageStudioModels.length) select.innerHTML = '<option value="">لا توجد موديلات صور متاحة</option>';
    renderImageModelPrice();
    $("imageStudioStatus").textContent = (data.free_image_models || []).length
      ? "تم العثور على موديل صور مجاني؛ تفعيل حصته يتطلب ربطه بنظام الحصص."
      : "لم يظهر حاليًا أي موديل إنشاء صور مجاني في OpenRouter. الموديلات المجانية النصية لا تنشئ صورًا.";
  }catch(error){
    $("imageStudioStatus").textContent = error.message || "تعذر تحميل موديلات الصور.";
  }
}
$("imageModel")?.addEventListener("change", renderImageModelPrice);
$("imageResolution")?.addEventListener("change", renderImageModelPrice);
$("refreshImageModelsBtn")?.addEventListener("click", loadImageStudioModels);
$("generateImageBtn")?.addEventListener("click", async () => {
  const prompt = $("imagePrompt").value.trim();
  const picked = selectedImageModel();
  if(!prompt){ notify("اكتب وصف الصورة أولًا."); return; }
  if(!picked.provider || !picked.model){ notify("اختار موديل صور متاحًا."); return; }
  const button = $("generateImageBtn");
  button.disabled = true;
  $("imageStudioResult").innerHTML = "";
  try{
    $("imageStudioStatus").textContent = "بحسب تكلفة المزود ورصيد المحفظة...";
    let quote = pendingImageQuote;
    if(quote && (quote._prompt !== prompt || quote.provider !== picked.provider || quote.model !== picked.model ||
       quote._resolution !== $("imageResolution").value || quote._aspect_ratio !== $("imageAspectRatio").value)){
      pendingImageQuote = null;
      quote = null;
    }
    if(!quote){
      quote = await api("/api/images/quote", {
        method:"POST",
        body:JSON.stringify({prompt, provider:picked.provider, model:picked.model,
          resolution:$("imageResolution").value, aspect_ratio:$("imageAspectRatio").value})
      });
      quote._prompt = prompt;
      quote._resolution = $("imageResolution").value;
      quote._aspect_ratio = $("imageAspectRatio").value;
    }
    const summary = [
      "تأكيد إنشاء صورة واحدة:",
      "المزوّد: " + quote.provider + " / " + quote.model,
      "تكلفة المزود التقديرية: $" + Number(quote.provider_estimate_usd).toFixed(6),
      "السعر شامل هامش Mintora 20%: $" + Number(quote.customer_estimate_usd).toFixed(6),
      "حجز المحفظة الاحتياطي: " + Number(quote.reserve_units).toLocaleString("en-US") + " وحدة",
      "الرصيد المتاح: " + Number(quote.available_units).toLocaleString("en-US") + " وحدة",
      "السعر النهائي يُسوّى حسب تكلفة المزود الفعلية."
    ].join("\n");
    if(!window.confirm(summary)) { pendingImageQuote = null; $("imageStudioStatus").textContent = "تم الإلغاء قبل الاتصال بالمزود."; return; }
    $("imageStudioStatus").textContent = "جاري إنشاء الصورة...";
    const result = await api("/api/images/generate", {
      method:"POST", body:JSON.stringify({quote_id:quote.quote_id, accepted:true})
    });
    if(result.approval_required){
      pendingImageQuote = quote;
      $("imageStudioStatus").textContent = result.message + " رقم طلب الاعتماد: " + result.approval_id + ". بعد اعتماد المدير العام اضغط إنشاء الصورة مرة أخرى بنفس التقدير إذا لم تنتهِ صلاحيته.";
      return;
    }
    if(!result.ok) throw new Error(result.error || "تعذر إنشاء الصورة.");
    pendingImageQuote = null;
    $("imageStudioStatus").textContent = "تم إنشاء الصورة وتسوية التكلفة الفعلية: $" +
      Number(result.provider_cost_usd).toFixed(6) + " + 20%، والخصم " +
      Number(result.charged_units).toLocaleString("en-US") + " وحدة Mintora.";
    $("imageStudioResult").innerHTML = '<img class="media-fluid" alt="الصورة المنشأة" src="' +
      esc(result.image_url) + '"><p><a class="btn primary" href="' + esc(result.image_url) + '?download=1" download>تنزيل الصورة</a></p>';
    loadAll();
  }catch(error){
    $("imageStudioStatus").textContent = "تعذر إنشاء الصورة: " + error.message;
  }finally{
    button.disabled = false;
  }
});

function switchPage(name){
  if(name === "image-studio") loadImageStudioModels();
  if(name === "voice") loadVoice();
  if(name === "mail") loadGmailInbox();
  if(name === "approvals"){ if(canApproveSensitive()) loadApprovals(); loadApprovalCenter(); }
  if(name === "company-brain") loadCompanyBrain();
  document.querySelectorAll("[data-page]").forEach(b => b.classList.toggle("active", b.dataset.page === name));
  document.querySelectorAll(".page").forEach(p => p.classList.toggle("active", p.id === name));
  const btn = document.querySelector(`[data-page="${name}"]`);
  $("pageTitle").textContent = btn ? btn.textContent.replace(/^\S+\s/, "").trim() : name;
}

document.querySelectorAll("[data-page]").forEach(b => b.addEventListener("click", () => switchPage(b.dataset.page)));


if($("walletPolicySubmitBtn")) $("walletPolicySubmitBtn").addEventListener("click", async () => {
  if(!(isPlatformAdmin() || ["owner", "admin"].includes(currentRole))) return;
  const title = $("walletPolicyTitleInput").value.trim();
  const summary = $("walletPolicySummaryInput").value.trim();
  const affectedModels = $("walletPolicyModelsInput").value.split(/[\n,;]+/).map(x => x.trim()).filter(Boolean);
  const marginRaw = $("walletPolicyMarginInput").value.trim();
  const margin = marginRaw === "" ? null : Number(marginRaw);
  const conversionRaw = $("walletPolicyConversionInput").value.trim();
  const conversion = conversionRaw === "" ? null : Number(conversionRaw);
  const priceRows = [];
  if(isPlatformAdmin()){
    const rawPriceRows = $("walletPolicyPricesInput")?.value || "";
    for(const [index, line] of rawPriceRows.split(/\n+/).entries()){
      if(!line.trim()) continue;
      const parts = line.split("|").map(value => value.trim());
      if(parts.length !== 3){
        notify("سطر السعر رقم " + (index + 1) + " لازم يكون: model-id | input | output.");
        return;
      }
      const [model, inputPriceRaw, outputPriceRaw] = parts;
      const inputPrice = Number(inputPriceRaw), outputPrice = Number(outputPriceRaw);
      if(!/^[A-Za-z0-9._:-]{1,160}$/.test(model) || model.includes("/") ||
         !affectedModels.includes(model) || !Number.isFinite(inputPrice) || inputPrice < 0 ||
         !Number.isFinite(outputPrice) || outputPrice < 0){
        notify("راجع سطر السعر رقم " + (index + 1) + ": الموديل لازم يكون ضمن القائمة والأسعار أرقامًا غير سالبة. أسعار OpenRouter تأتي تلقائيًا.");
        return;
      }
      priceRows.push({model, prompt_usd_per_million:inputPrice, completion_usd_per_million:outputPrice, source:"platform_admin_manual_rate"});
    }
  }
  if(!title || !summary || !affectedModels.length || (margin !== null && (!Number.isFinite(margin) || margin < 0 || margin > 100)) || (conversion !== null && (!Number.isFinite(conversion) || conversion <= 0))){
    notify("أكمل عنوان التحديث وملخصه والموديلات، وتأكد من نسبة الهامش إن أدخلتها.");
    return;
  }
  try{
    await api("/api/wallet/policy/proposals", {method:"POST", body:JSON.stringify({
      title, summary, affected_models:affectedModels, service_margin_percent:margin,
      usd_to_mintora_units_rate:conversion, model_price_snapshot:priceRows,
      effective_at:$("walletPolicyEffectiveInput").value.trim()
    })});
    $("walletPolicyTitleInput").value = "";
    $("walletPolicySummaryInput").value = "";
    $("walletPolicyModelsInput").value = "";
    if($("walletPolicyPricesInput")) $("walletPolicyPricesInput").value = "";
    $("walletPolicyMarginInput").value = "";
    $("walletPolicyConversionInput").value = "";
    $("walletPolicyEffectiveInput").value = "";
    walletPolicyData = await api("/api/wallet/policy");
    renderWalletPolicy();
    notify("تم إرسال المقترح. لم تتغير أي تعريفة بعد؛ ينتظر قرار المدير العام.");
  }catch(error){ notify(error.message); }
});

if($("walletPolicyProposals")) $("walletPolicyProposals").addEventListener("click", async event => {
  const button = event.target.closest("[data-wallet-policy-decision]");
  if(!button) return;
  const decision = button.dataset.walletPolicyDecision;
  const proposalId = button.dataset.proposalId;
  const message = decision === "approve"
    ? "اعتماد هذه السياسة سيحفظ إصدارًا جديدًا في ملف السياسة الخارجي، ثم يتطلب موافقة كل عميل متأثر. هل تؤكد؟"
    : "هل تؤكد رفض مقترح التعريفة؟";
  if(!window.confirm(message)) return;
  try{
    await api("/api/wallet/policy/proposals/" + encodeURIComponent(proposalId) + "/decision", {
      method:"POST", body:JSON.stringify({decision, confirmed:decision === "approve"})
    });
    walletPolicyData = await api("/api/wallet/policy");
    renderWalletPolicy();
    notify(decision === "approve" ? "تم اعتماد إصدار السياسة. ينتظر موافقة العملاء المتأثرين." : "تم رفض المقترح دون تغيير الأسعار.");
  }catch(error){ notify(error.message); }
});

if($("walletPolicyCustomerAction")) $("walletPolicyCustomerAction").addEventListener("click", async event => {
  if(!event.target.closest("#walletPolicyAcceptBtn")) return;
  const version = Number(walletPolicyData?.policy?.version || 0);
  if(!version || !window.confirm("أؤكد أنني راجعت ملخص التعريفة وأوافق على الإصدار المعروض. هذا لا ينفذ خصمًا الآن.")) return;
  try{
    await api("/api/wallet/policy/accept", {method:"POST", body:JSON.stringify({accepted:true, policy_version:version})});
    walletPolicyData = await api("/api/wallet/policy");
    renderWalletPolicy();
    notify("تم تسجيل موافقة مسؤول الحساب على إصدار السياسة.");
  }catch(error){ notify(error.message); }
});

if($("openrouterCatalogSearch")) $("openrouterCatalogSearch").addEventListener("input", () => { openrouterCatalogVisibleCount = 60; renderOpenRouterCatalog(); });
if($("freeModelReviewSearch")) $("freeModelReviewSearch").addEventListener("input", renderFreeModelReviewCatalog);
if($("openrouterCatalogList")) $("openrouterCatalogList").addEventListener("click", event => {
  if(!event.target.closest("#openrouterCatalogMoreBtn")) return;
  openrouterCatalogVisibleCount += 60;
  renderOpenRouterCatalog();
});

if($("walletRequestTopupBtn")) $("walletRequestTopupBtn").addEventListener("click", async () => {
  const amount = Number($("walletTopupAmount").value);
  const currency = $("walletTopupCurrency").value;
  const receiptRef = $("walletReceiptRef").value.trim();
  if(!Number.isSafeInteger(amount) || amount <= 0 || !receiptRef){
    notify("أدخل مبلغ التحويل ومرجع الإيصال أولاً.");
    return;
  }
  try{
    const result = await api("/api/wallet/topup-requests", {
      method: "POST",
      body: JSON.stringify({amount_minor: amount, currency, receipt_ref: receiptRef}),
    });
    $("walletTopupAmount").value = "";
    $("walletReceiptRef").value = "";
    notify("تم تسجيل طلب الشحن للمراجعة، ولم يتم إضافة رصيد بعد.");
    await loadAll();
  }catch(error){ notify(error.message); }
});

if($("walletPlatformFundBtn")) $("walletPlatformFundBtn").addEventListener("click", async () => {
  const amountMinor = Number($("walletPlatformFundAmount").value);
  const amountUnits = Number($("walletPlatformFundUnits").value);
  const currency = $("walletPlatformFundCurrency").value;
  const receiptRef = $("walletPlatformFundReceipt").value.trim();
  const idempotencyKey = $("walletPlatformFundKey").value.trim();
  if(!Number.isSafeInteger(amountMinor) || amountMinor <= 0 || !Number.isSafeInteger(amountUnits) || amountUnits <= 0 || !receiptRef || !idempotencyKey){
    notify("أكمل مبلغ الإيداع ووحدات Mintora ومرجع الإيصال ومفتاح منع التكرار.");
    return;
  }
  if(!window.confirm("هل راجعت الإيصال وتأكدت أن المبلغ دخل حساب المنصة بالفعل؟")) return;
  try{
    await api("/api/wallet/admin/fund-platform", {
      method: "POST",
      body: JSON.stringify({amount_minor: amountMinor, amount_units: amountUnits, currency, receipt_ref: receiptRef, idempotency_key: idempotencyKey, confirmed: true}),
    });
    notify("تم تسجيل تمويل حساب المنصة بعد إدخال مرجع الإيصال.");
    await loadAll();
  }catch(error){ notify(error.message); }
});

if($("walletAdminTopupRequests")) $("walletAdminTopupRequests").addEventListener("click", async event => {
  const approve = event.target.closest("[data-wallet-approve]");
  const reject = event.target.closest("[data-wallet-reject]");
  if(approve){
    const id = approve.dataset.walletApprove;
    const units = Number(document.querySelector(`[data-wallet-units="${id}"]`)?.value);
    const idempotencyKey = document.querySelector(`[data-wallet-idem="${id}"]`)?.value.trim();
    if(!Number.isSafeInteger(units) || units <= 0 || !idempotencyKey){
      notify("حدد وحدات Mintora ومفتاح منع التكرار قبل الاعتماد.");
      return;
    }
    if(!window.confirm("تأكيد تحويل وحدات Mintora من حساب المنصة إلى حساب العميل؟")) return;
    try{
      await api("/api/wallet/admin/topup-requests/" + encodeURIComponent(id) + "/approve", {
        method: "POST",
        body: JSON.stringify({decision: "approve", amount_units: units, idempotency_key: idempotencyKey}),
      });
      notify("تم اعتماد التحويل وتسجيله في دفتر المحفظة.");
      await loadAll();
    }catch(error){ notify(error.message); }
  }else if(reject){
    const id = reject.dataset.walletReject;
    if(!window.confirm("تأكيد رفض طلب الشحن؟")) return;
    try{
      await api("/api/wallet/admin/topup-requests/" + encodeURIComponent(id) + "/reject", {
        method: "POST",
        body: JSON.stringify({reason: "تم رفض الطلب بعد مراجعة مرجع الإيصال."}),
      });
      notify("تم رفض طلب الشحن وتسجيل القرار.");
      await loadAll();
    }catch(error){ notify(error.message); }
  }
});

if($("walletReconcileBtn")) $("walletReconcileBtn").addEventListener("click", async () => {
  try{
    walletAdminReconciliationData = await api("/api/wallet/admin/reconciliation");
    renderWalletReconciliation(walletAdminReconciliationData);
  }catch(error){ notify(error.message); }
});

if($("walletSpendApprovals")) $("walletSpendApprovals").addEventListener("click", async event => {
  const button = event.target.closest("[data-wallet-spend-decision]");
  if(!button) return;
  const decision = button.dataset.walletSpendDecision;
  const approvalId = button.dataset.approvalId;
  const message = decision === "approve"
    ? "اعتماد هذا الطلب يسمح بمحاولة مزود واحدة للمهمة المحددة وبحد تقديري لا يتجاوز وحدات Mintora الموضحة. هل تؤكد؟"
    : "هل تؤكد رفض إنفاق هذه المهمة؟";
  if(!window.confirm(message)) return;
  try{
    await api("/api/wallet/admin/spend-approvals/" + encodeURIComponent(approvalId) + "/decision", {
      method:"POST", body:JSON.stringify({decision, confirmed:true})
    });
    notify(decision === "approve" ? "تم اعتماد محاولة الإنفاق. على مسؤول حساب العميل إعادة تشغيل المهمة." : "تم رفض طلب الإنفاق ومنع المحاولة.");
    await loadAll();
  }catch(error){ notify(error.message); }
});

if($("walletAdminReservations")) $("walletAdminReservations").addEventListener("click", async event => {
  const release = event.target.closest("[data-wallet-release]");
  if(!release) return;
  const id = release.dataset.walletRelease;
  const reason = document.querySelector(`[data-wallet-release-reason="${id}"]`)?.value.trim();
  if(!reason){
    notify("اكتب سبب المراجعة وإثبات عدم الخصم قبل تحرير الحجز.");
    return;
  }
  if(!window.confirm("تحرير الحجز سيعيد وحداته للعميل. لا تؤكد إلا بعد التحقق من عدم خصم المزود.")) return;
  try{
    await api("/api/wallet/admin/reservations/" + encodeURIComponent(id) + "/release", {
      method: "POST",
      body: JSON.stringify({confirmed_no_charge: true, reason}),
    });
    notify("تم تحرير الحجز بعد تأكيد المراجعة.");
    await loadAll();
  }catch(error){ notify(error.message); }
});
document.querySelectorAll("[data-close]").forEach(b => b.addEventListener("click", () => $(b.dataset.close).classList.remove("show")));
if($("platformDirectoryRefreshBtn")) $("platformDirectoryRefreshBtn").addEventListener("click", async () => {
  try{
    const month = encodeURIComponent($("usageMonth")?.value || new Date().toISOString().slice(0,7));
    platformDirectoryData = await api("/api/admin/overview?month=" + month);
    platformAdminAuditData = await api("/api/admin/audit?limit=40");
    renderPlatformDirectory();
    renderPlatformAdminAudit();
    notify("اتحدّث دليل المنصة وسجل الإدارة.");
  }catch(error){ notify(error.message); }
});
if($("platformDirectoryList")) $("platformDirectoryList").addEventListener("click", async event => {
  const officeButton = event.target.closest("[data-platform-office-subscription]");
  if(officeButton){
    const tenantId = officeButton.dataset.platformOfficeSubscription;
    const officeId = Number(officeButton.dataset.officeId);
    const status = officeButton.dataset.nextStatus;
    const label = status === "cancelled" ? "إلغاء اشتراك هذا المكتب" : "إعادة تفعيل اشتراك هذا المكتب";
    if(!Number.isInteger(officeId) || officeId <= 0) return;
    if(!window.confirm(label + "؟ سيتم الاحتفاظ بمهام المكتب وسجلاته، ولن يتم تعديل المحفظة.")) return;
    try{
      await api("/api/admin/tenants/" + encodeURIComponent(tenantId) + "/offices/" + officeId + "/subscription", {
        method:"PATCH", body:JSON.stringify({status}),
      });
      notify(status === "cancelled" ? "تم إلغاء اشتراك المكتب مع الاحتفاظ ببياناته." : "تمت إعادة تفعيل اشتراك المكتب.");
      await loadAll();
    }catch(error){ notify(error.message); }
    return;
  }
  const button = event.target.closest("[data-platform-tenant-status]");
  if(!button) return;
  const tenantId = button.dataset.platformTenantStatus;
  const status = button.dataset.nextStatus;
  const label = status === "suspended" ? "إيقاف حساب العميل" : "إعادة تفعيل حساب العميل";
  if(!window.confirm(label + "؟ سيتم إبطال جلسات المستخدمين الحالية.")) return;
  try{
    await api("/api/admin/tenants/" + encodeURIComponent(tenantId) + "/status", {
      method:"PATCH", body:JSON.stringify({status}),
    });
    notify(status === "suspended" ? "تم إيقاف مساحة العميل." : "تمت إعادة تفعيل مساحة العميل.");
    await loadAll();
  }catch(error){ notify(error.message); }
});
if($("platformTenantCreateForm")) $("platformTenantCreateForm").addEventListener("submit", async event => {
  event.preventDefault();
  if(!isPlatformAdmin()) return;
  const name = $("platformTenantName").value.trim();
  const email = $("platformTenantEmail").value.trim();
  const password = $("platformTenantPassword").value;
  if(password.length < 12){ notify("كلمة المرور لازم تكون 12 حرفًا على الأقل."); return; }
  try{
    await api("/api/admin/tenants", {
      method:"POST", body:JSON.stringify({name,email,password}),
    });
    $("platformTenantCreateForm").reset();
    notify("تم إنشاء مساحة العميل العادية بنجاح.");
    await loadAll();
  }catch(error){ notify(error.message); }
});

if($("modelRateProvider")) $("modelRateProvider").addEventListener("change", renderModelRateEditor);
if($("modelRateModel")) $("modelRateModel").addEventListener("change", fillModelRateForm);
if($("modelRateRefreshBtn")) $("modelRateRefreshBtn").addEventListener("click", async () => {
  try{
    const data = await api("/api/admin/pricing/rate-card");
    platformRateCardData = data.rate_card;
    renderModelRateEditor();
    notify("تم تحديث بطاقة أسعار الموديلات.");
  }catch(error){ notify(error.message); }
});
if($("modelRateForm")) $("modelRateForm").addEventListener("submit", async event => {
  event.preventDefault();
  const button = $("modelRateForm").querySelector("button[type='submit']");
  button.disabled = true;
  try{
    const result = await api("/api/admin/pricing/rate-card", {method:"PUT", body:JSON.stringify({
      provider:$("modelRateProvider").value,
      model:$("modelRateModel").value,
      input_usd_per_million:$("modelRateInput").value,
      cached_input_usd_per_million:$("modelRateCached").value || null,
      output_usd_per_million:$("modelRateOutput").value,
      effective_from:$("modelRateEffective").value
    })});
    const refreshed = await api("/api/admin/pricing/rate-card");
    platformRateCardData = refreshed.rate_card;
    renderModelRateEditor();
    notify("تم حفظ سعر الموديل. " + result.version);
  }catch(error){ notify(error.message); }
  finally{ button.disabled = false; }
});
if($("usageRefreshBtn")) $("usageRefreshBtn").addEventListener("click", async () => { try { platformUsageData = await api("/api/admin/usage/trends?month=" + encodeURIComponent($("usageMonth").value)); renderPlatformUsage(); } catch(error) { notify(error.message); } });
if($("usageMonth")) $("usageMonth").addEventListener("change", async () => { try { platformUsageData = await api("/api/admin/usage/trends?month=" + encodeURIComponent($("usageMonth").value)); renderPlatformUsage(); } catch(error) { notify(error.message); } });
$("refreshBtn").addEventListener("click", loadAll);

function showAuthView(view){
  const views = ["loginView", "registerView", "forgotView", "resetView"];
  views.forEach(id => {
    const element = $(id);
    if(element) element.classList.toggle("hidden", id !== view);
  });
}
$("showRegister")?.addEventListener("click", () => showAuthView("registerView"));
$("showLogin")?.addEventListener("click", () => showAuthView("loginView"));
$("showForgot")?.addEventListener("click", () => showAuthView("forgotView"));
$("forgotBack")?.addEventListener("click", () => showAuthView("loginView"));

$("registerForm")?.addEventListener("submit", async e => {
  e.preventDefault();
  const form = $("registerForm");
  const button = form.querySelector("button[type='submit']");
  const password = $("registerPassword").value;
  if(password !== $("registerConfirm").value){ notify("كلمتا المرور غير متطابقتين."); return; }
  if(password.length < 16){ notify("كلمة المرور يجب ألا تقل عن 16 حرفاً."); return; }
  if(button) button.disabled = true;
  try{
    const response = await fetch("/api/v2/auth/register", {
      method:"POST", credentials:"same-origin",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({
        display_name:$("registerDisplayName").value.trim(),
        place_name:$("registerName").value.trim(),
        email:$("registerEmail").value.trim(),
        password
      })
    });
    const data = await response.json().catch(() => ({}));
    if(!response.ok) throw new Error(data.error || ("HTTP " + response.status));
    form.reset();
    showAuthView("loginView");
    notify("تم استلام طلبك. سيظل الحساب معلقاً حتى تراجعه الإدارة وتحدد الدور والنطاق.");
  }catch(error){ notify(error.message); }
  finally{ if(button) button.disabled = false; }
});

$("loginForm").addEventListener("submit", async e => {
  e.preventDefault();
  const button = $("loginForm").querySelector("button[type='submit'], button:not([type])");
  if(button) button.disabled = true;
  try{
    const response = await fetch("/api/v2/auth/login", {
      method:"POST", credentials:"same-origin",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({
        email:$("username").value.trim(),
        password:$("password").value,
        place_name:$("placeName").value.trim()
      })
    });
    const data = await response.json().catch(() => ({}));
    if(!response.ok) throw new Error(data.error || ("HTTP " + response.status));
    csrfToken = data.csrf_token || "";
    if(data.role !== "super_admin"){
      notify("تم التحقق من الحساب. سيظل الوصول التشغيلي مغلقاً حتى اكتمال ربط صلاحيات الأدوار في المرحلة الثالثة.");
      return;
    }
    const sessionInfo = await api("/api/auth/session");
    currentRole = sessionInfo.role || "superadmin";
    applyRoleUi();
    $("password").value = "";
    $("login").classList.add("hidden");
    $("app").classList.remove("hidden");
    await loadAll();
    await loadRbacPendingUsers();
  }catch(err){ notify(err.message); }
  finally{ if(button) button.disabled = false; }
});

$("forgotForm")?.addEventListener("submit", async e => {
  e.preventDefault();
  const button = $("forgotForm").querySelector("button[type='submit']");
  if(button) button.disabled = true;
  try{
    const response = await fetch("/api/v2/auth/forgot-password", {
      method:"POST", credentials:"same-origin",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({
        email:$("forgotEmail").value.trim(),
        place_name:$("forgotPlaceName").value.trim()
      })
    });
    const data = await response.json().catch(() => ({}));
    if(!response.ok) throw new Error(data.error || ("HTTP " + response.status));
    notify(data.message || "إذا كانت البيانات مطابقة لحساب مسجل، فستصلك تعليمات الاستعادة.");
    showAuthView("loginView");
  }catch(error){ notify(error.message); }
  finally{ if(button) button.disabled = false; }
});

$("resetForm")?.addEventListener("submit", async e => {
  e.preventDefault();
  const password = $("resetPassword").value;
  if(password !== $("resetConfirm").value){ notify("كلمتا المرور غير متطابقتين."); return; }
  if(password.length < 16){ notify("كلمة المرور يجب ألا تقل عن 16 حرفاً."); return; }
  const token = new URLSearchParams(window.location.hash.slice(1)).get("reset_token") || "";
  const button = $("resetForm").querySelector("button[type='submit']");
  if(button) button.disabled = true;
  try{
    const response = await fetch("/api/v2/auth/reset-password", {
      method:"POST", credentials:"same-origin",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({token, new_password:password})
    });
    const data = await response.json().catch(() => ({}));
    if(!response.ok) throw new Error(data.error || ("HTTP " + response.status));
    $("resetForm").reset();
    window.history.replaceState({}, "", window.location.pathname);
    showAuthView("loginView");
    notify("تم تغيير كلمة المرور. سجّل الدخول من جديد.");
  }catch(error){ notify(error.message); }
  finally{ if(button) button.disabled = false; }
});

async function loadRbacPendingUsers(){
  const panel = $("rbacPendingUsers");
  if(!panel || !isPlatformAdmin()) return;
  try{
    const data = await api("/api/v2/admin/users");
    const users = data.users || [];
    panel.innerHTML = users.map(user => {
      const locations = (user.locations || []).map(item =>
        '<option value="' + esc(item.id) + '">' + esc(item.name) + '</option>'
      ).join("");
      const departments = (user.departments || []).map(item =>
        '<option value="' + esc(item.id) + '" data-location-id="' + esc(item.location_id) + '">' + esc(item.name) + '</option>'
      ).join("");
      return '<article class="dcard mt-10" data-rbac-pending-user="' + esc(user.id) + '" data-org-id="' + esc(user.organization_id) + '">' +
        '<div class="pct">' + esc(user.organization_name) + ' · ' + esc(user.created_at) + '</div>' +
        '<h4>' + esc(user.display_name) + '</h4><p dir="ltr">' + esc(user.email) + '</p>' +
        '<div class="form-grid">' +
          '<div class="field"><label>الدور المطلوب</label><select data-rbac-role>' +
            '<option value="organization_admin">مدير المؤسسة</option>' +
            '<option value="location_manager">مدير فرع</option>' +
            '<option value="client_worker">عميل / عامل</option>' +
          '</select></div>' +
          '<div class="field"><label>الفرع (للمدير والعامل)</label><select data-rbac-location><option value="">اختر الفرع</option>' + locations + '</select></div>' +
          '<div class="field"><label>القسم (للعامل فقط)</label><select data-rbac-department><option value="">اختر القسم</option>' + departments + '</select></div>' +
        '</div><div class="actions mt-8"><button class="primary" type="button" data-rbac-approve="' + esc(user.id) + '">اعتماد وتفعيل الحساب</button></div>' +
      '</article>';
    }).join("") || '<div class="empty">لا توجد طلبات تسجيل معلقة.</div>';
  }catch(error){ panel.textContent = error.message; }
}
$("rbacPendingRefreshBtn")?.addEventListener("click", loadRbacPendingUsers);
$("rbacPendingUsers")?.addEventListener("change", event => {
  const card = event.target.closest("[data-rbac-pending-user]");
  if(!card || !event.target.matches("[data-rbac-location]")) return;
  const selected = event.target.value;
  const department = card.querySelector("[data-rbac-department]");
  Array.from(department.options).forEach(option => {
    if(option.value) option.hidden = option.dataset.locationId !== selected;
  });
  if(department.selectedOptions[0]?.hidden) department.value = "";
});
$("rbacPendingUsers")?.addEventListener("click", async event => {
  const button = event.target.closest("[data-rbac-approve]");
  if(!button) return;
  const card = button.closest("[data-rbac-pending-user]");
  const role = card.querySelector("[data-rbac-role]").value;
  const location = card.querySelector("[data-rbac-location]").value;
  const department = card.querySelector("[data-rbac-department]").value;
  const payload = {
    role_key: role,
    organization_id: card.dataset.orgId,
    location_id: role === "organization_admin" ? null : location,
    department_id: role === "client_worker" ? department : null
  };
  if(role !== "organization_admin" && !location){ notify("اختر الفرع أولاً."); return; }
  if(role === "client_worker" && !department){ notify("اختر القسم أولاً."); return; }
  button.disabled = true;
  try{
    await api("/api/v2/admin/users/" + encodeURIComponent(button.dataset.rbacApprove) + "/approve", {
      method:"POST", body:JSON.stringify(payload)
    });
    notify("تم اعتماد الحساب وتفعيل الدور والنطاق المحددين.");
    await loadRbacPendingUsers();
  }catch(error){ notify(error.message); }
  finally{ button.disabled = false; }
});
$("refreshApprovalsBtn").addEventListener("click", loadApprovals);
$("approvalCenterRefreshBtn")?.addEventListener("click", loadApprovalCenter);
$("brainRefreshBtn")?.addEventListener("click", loadCompanyBrain);
$("brainSearch")?.addEventListener("input", () => {
  clearTimeout(window.__mintoraBrainSearchTimer);
  window.__mintoraBrainSearchTimer = setTimeout(loadCompanyBrain, 250);
});
$("brainSubmitBtn")?.addEventListener("click", async () => {
  const button = $("brainSubmitBtn");
  const payload = {
    kind: $("brainKind").value, title: $("brainTitle").value.trim(),
    content: $("brainContent").value.trim(), source_ref: $("brainSource").value.trim() || null,
    tags: $("brainTags").value.split(",").map(value => value.trim()).filter(Boolean)
  };
  if(!payload.title || !payload.content){ notify("اكتب عنوان المعلومة ومحتواها أولاً."); return; }
  button.disabled = true;
  try{
    await api("/api/company-brain/entries", {method:"POST", body:JSON.stringify(payload)});
    $("brainTitle").value = ""; $("brainContent").value = ""; $("brainSource").value = ""; $("brainTags").value = "";
    $("brainStatus").textContent = "تم إرسال المعلومة للمراجعة. لن تستخدمها المكاتب قبل اعتمادها.";
    notify("تم إرسال المعلومة للمراجعة.");
    await loadCompanyBrain();
  }catch(error){ $("brainStatus").textContent = error.message; }
  finally{ button.disabled = false; }
});
$("brainPendingList")?.addEventListener("click", async event => {
  const button = event.target.closest("[data-brain-decision]");
  if(!button) return;
  const decision = button.dataset.brainDecision;
  if(!confirm(decision === "approve" ? "اعتماد هذه المعلومة وإتاحتها كسياق للمكاتب؟" : "تأكيد رفض هذه المعلومة؟")) return;
  try{
    await api("/api/company-brain/entries/" + encodeURIComponent(button.dataset.brainId) + "/decision", {
      method:"POST", body:JSON.stringify({
        decision, version:Number(button.dataset.brainVersion),
        content_sha256:button.dataset.brainSha
      })
    });
    notify(decision === "approve" ? "تم اعتماد المعلومة." : "تم رفض المعلومة.");
    await loadCompanyBrain();
  }catch(error){ notify(error.message); }
});
$("approvalRequestBtn")?.addEventListener("click", async () => {
  const button = $("approvalRequestBtn");
  let payload;
  try{ payload = JSON.parse($("approvalPayload").value); }
  catch(_){ notify("تفاصيل الإجراء يجب أن تكون JSON صحيحة."); return; }
  const actionType = $("approvalActionType").value.trim();
  const reason = $("approvalReason").value.trim();
  if(!actionType || !reason || !payload || typeof payload !== "object" || Array.isArray(payload)){
    notify("أكمل نوع الإجراء وسببه، وأدخل كائن JSON صحيحًا."); return;
  }
  button.disabled = true;
  try{
    const key = (window.crypto?.randomUUID ? window.crypto.randomUUID() : "req-" + Date.now() + "-" + Math.random().toString(16).slice(2));
    await api("/api/approval-center/requests", {method:"POST", body:JSON.stringify({
      action_type:actionType, action_payload:payload, reason, idempotency_key:key
    })});
    $("approvalPayload").value = ""; $("approvalReason").value = "";
    $("approvalCenterStatus").textContent = "تم إرسال الطلب. لن ينفذ الإجراء تلقائيًا بعد الاعتماد.";
    notify("تم إرسال طلب الاعتماد.");
    await loadApprovalCenter();
  }catch(error){ $("approvalCenterStatus").textContent = error.message; }
  finally{ button.disabled = false; }
});
$("approvalCenterList")?.addEventListener("click", async event => {
  const ingestionButton = event.target.closest("[data-ingestion-decision]");
  if(ingestionButton){
    const decision = ingestionButton.dataset.ingestionDecision;
    const prompt = decision === "promote"
      ? "نقل المحتوى المعزول إلى Company Brain كعنصر معلّق للمراجعة الثانية؟"
      : "رفض المصدر وإغلاق مراجعته؟";
    if(!confirm(prompt)) return;
    try{
      await api("/api/company-brain/ingestion/" + encodeURIComponent(ingestionButton.dataset.ingestionId) + "/decision", {
        method:"POST", body:JSON.stringify({decision})
      });
      notify(decision === "promote" ? "تم النقل إلى Company Brain، وما زال يحتاج اعتمادًا منفصلًا." : "تم رفض المصدر.");
      await loadApprovalCenter();
      await loadCompanyBrain();
    }catch(error){ notify(error.message); }
    return;
  }
  const executeButton = event.target.closest("[data-approved-execute]");
  if(executeButton){
    if(!confirm("تنفيذ الإجراء المحلي المعتمد بالبصمة المعروضة؟ لا يمكن إعادة استخدام هذا الاعتماد.")) return;
    try{
      await api("/api/approval-center/requests/" + encodeURIComponent(executeButton.dataset.approvalId) + "/execute", {
        method:"POST", body:JSON.stringify({action_sha256:executeButton.dataset.approvalSha})
      });
      notify("تم تنفيذ الإجراء المعتمد وتسجيل النتيجة.");
      await loadApprovalCenter();
      await loadCompanyBrain();
    }catch(error){ notify(error.message); }
    return;
  }
  const brainButton = event.target.closest("[data-brain-center-decision]");
  if(brainButton){
    const decision = brainButton.dataset.brainCenterDecision;
    if(!confirm(decision === "approve" ? "اعتماد هذه المعلومة وإتاحتها لكل المكاتب؟" : "تأكيد رفض هذه المعلومة؟")) return;
    try{
      await api("/api/company-brain/entries/" + encodeURIComponent(brainButton.dataset.brainId) + "/decision", {
        method:"POST", body:JSON.stringify({decision, version:Number(brainButton.dataset.brainVersion), content_sha256:brainButton.dataset.brainSha})
      });
      notify(decision === "approve" ? "تم اعتماد معلومة Company Brain." : "تم رفض المعلومة.");
      await loadApprovalCenter();
      await loadCompanyBrain();
    }catch(error){ notify(error.message); }
    return;
  }
  const lessonButton = event.target.closest("[data-lesson-center-approval]");
  if(lessonButton){
    if(!confirm("اعتماد هذا الدرس المؤسسي وإتاحته كسياق للمكاتب؟")) return;
    try{
      await api("/api/learning/lessons/" + Number(lessonButton.dataset.lessonCenterApproval) + "/approve", {
        method:"POST", body:JSON.stringify({content_sha256:lessonButton.dataset.lessonSha})
      });
      notify("تم اعتماد الدرس المؤسسي.");
      await loadApprovalCenter();
    }catch(error){ notify(error.message); }
    return;
  }
  const button = event.target.closest("[data-generic-approval]");
  if(!button) return;
  const decision = button.dataset.genericApproval;
  if(!confirm(decision === "approve" ? "تأكيد اعتماد الإجراء المحدد كما هو موضح؟" : "تأكيد رفض الإجراء المحدد؟")) return;
  try{
    await api("/api/approval-center/requests/" + encodeURIComponent(button.dataset.approvalId) + "/decision", {
      method:"POST", body:JSON.stringify({decision, action_sha256:button.dataset.approvalSha})
    });
    notify(decision === "approve" ? "تم تسجيل الاعتماد. لم يتم تنفيذ الإجراء." : "تم تسجيل الرفض.");
    await loadApprovalCenter();
  }catch(error){ notify(error.message); }
});
$("approvalsList").addEventListener("click", async event => {
  const button = event.target.closest("[data-approval-decision]");
  if(!button) return;
  const decision = button.dataset.approvalDecision;
  const taskId = Number(button.dataset.taskId);
  if(!confirm(decision === "approve" ? "تأكيد الموافقة على هذا القرار؟" : "تأكيد رفض هذا القرار؟")) return;
  try{
    await api(`/api/tasks/${taskId}/human-approval`, {
      method:"POST", body:JSON.stringify({decision, result_sha256:button.dataset.resultSha})
    });
    notify(decision === "approve" ? "تم تسجيل الموافقة البشرية." : "تم تسجيل الرفض.");
    await loadApprovals();
  }catch(error){ notify(error.message); }
});

$("gmailConnectBtn").addEventListener("click", async () => {
  try{
    const data = await api("/api/gmail/oauth/start", {method:"POST", body:"{}"});
    if(!data.authorization_url) throw new Error("لم يتم استلام رابط موافقة Google.");
    window.location.assign(data.authorization_url);
  }catch(error){ notify(error.message); }
});

$("gmailAccountsPanel").addEventListener("click", async event => {
  const addAddress = event.target.closest("[data-gmail-allow-add]");
  const removeAddress = event.target.closest("[data-gmail-allow-remove]");
  if(addAddress || removeAddress){
    const connectionId = addAddress ? addAddress.dataset.gmailAllowAdd : removeAddress.dataset.gmailAllowRemove;
    const email = addAddress ? $(`gmailAllowInput-${connectionId}`).value.trim() : removeAddress.dataset.email;
    try{
      await api(`/api/gmail/accounts/${encodeURIComponent(connectionId)}/quick-reply-allowlist`, {
        method:addAddress ? "POST" : "DELETE", body:JSON.stringify({email})
      });
      notify(addAddress ? "تمت إضافة العنوان لقائمة الرد السريع." : "تمت إزالة العنوان من قائمة الرد السريع.");
      await loadGmailAccounts();
    }catch(error){ notify(error.message); }
    return;
  }
  const activate = event.target.closest("[data-gmail-activate]");
  const visibility = event.target.closest("[data-gmail-visibility]");
  try{
    if(activate){
      await api(`/api/gmail/accounts/${encodeURIComponent(activate.dataset.gmailActivate)}/activate`, {method:"POST", body:"{}"});
      notify("تم تبديل حساب Gmail النشط لهذه الجلسة.");
    }else if(visibility){
      const next = visibility.dataset.nextVisibility;
      await api(`/api/gmail/accounts/${encodeURIComponent(visibility.dataset.gmailVisibility)}/visibility`, {method:"PATCH", body:JSON.stringify({visibility:next})});
      notify(next === "private" ? "تم إخفاء الحساب عن بقية المستخدمين." : "تم تفعيل وضع المشاركة؛ يلزم منح كل مستخدم صلاحية منفصلة.");
    }
    await loadGmailAccounts();
    await loadGmailInbox();
  }catch(error){ notify(error.message); }
});

async function loadGmailInbox(){
  const list = $("gmailInboxList");
  if(!list) return;
  try{
    const active = await api("/api/gmail/active");
    if(!active.active_account){
      list.innerHTML = '<div class="empty">لا يوجد حساب Gmail نشط. افتح الإعدادات واختر حسابًا متاحًا.</div>';
      return;
    }
    const data = await api("/api/gmail/messages?limit=20");
    list.innerHTML = (data.messages || []).map(message => `
      <button class="dcard button-block-right" data-gmail-message="${esc(message.id)}">
        <strong>${esc(message.subject || "(بدون عنوان)")}</strong>
        <div class="pct" dir="ltr">${esc(message.from || "")}</div>
        <div class="hint">${esc(message.snippet || message.body_text || "")}</div>
      </button>`).join("") || '<div class="empty">صندوق الوارد فارغ.</div>';
  }catch(error){ list.textContent = error.message; }
}

$("gmailInboxList").addEventListener("click", async event => {
  const button = event.target.closest("[data-gmail-message]");
  if(!button) return;
  try{
    const data = await api(`/api/gmail/messages/${encodeURIComponent(button.dataset.gmailMessage)}`);
    gmailCurrentMessage = data.message;
    $("gmailMessagePreview").innerHTML = `<strong>${esc(data.message.subject || "(بدون عنوان)")}</strong><div class="pct" dir="ltr">${esc(data.message.from || "")}</div><p>${esc(data.message.body_text || data.message.snippet || "")}</p>`;
    $("gmailReplyTo").value = data.message.from || "";
    $("gmailReplyBody").value = "";
  }catch(error){ notify(error.message); }
});

$("gmailRefreshBtn").addEventListener("click", loadGmailInbox);
async function sendGmailReply(quickReply){
  if(!gmailCurrentMessage){ notify("اختر رسالة أولاً."); return; }
  const body = $("gmailReplyBody").value.trim();
  if(!body){ notify("اكتب نص الرد أولاً."); return; }
  if(!confirm(quickReply ? "تأكيد إرسال الرد السريع إلى هذا العنوان؟" : "تأكيد إرسال الرد اليدوي؟")) return;
  try{
    await api(`/api/gmail/messages/${encodeURIComponent(gmailCurrentMessage.id)}/reply`, {
      method:"POST", body:JSON.stringify({to:$("gmailReplyTo").value.trim(), body, quick_reply:quickReply, confirmed:true})
    });
    notify("تم إرسال الرد.");
    $("gmailReplyBody").value = "";
    await loadGmailInbox();
  }catch(error){ notify(error.message); }
}
$("gmailManualSendBtn").addEventListener("click", () => sendGmailReply(false));
$("gmailQuickSendBtn").addEventListener("click", () => sendGmailReply(true));

$("logoutBtn").addEventListener("click", async () => {
  try{ await api("/api/v2/auth/logout", {method:"POST", body:"{}"}); }
  catch(err){ notify(err.message); }
  csrfToken = "";
  currentRole = "";
  applyRoleUi();
  $("app").classList.add("hidden");
  $("login").classList.remove("hidden");
  $("password").value = "";
});

async function restoreOwnerSession(){
  if(new URLSearchParams(window.location.hash.slice(1)).get("reset_token")) return;
  try{
    const response = await fetch("/api/v2/auth/session", {credentials:"same-origin"});
    let data = await response.json();
    if(!data.authenticated){
      const legacyResponse = await fetch("/api/auth/session", {credentials:"same-origin"});
      data = await legacyResponse.json();
    }
    if(data.authenticated && (data.role === "super_admin" || data.role === "superadmin" || data.role === "owner" || data.role === "admin")){
      csrfToken = data.csrf_token || "";
      currentRole = data.role === "super_admin" ? "superadmin" : (data.role || "");
      applyRoleUi();
      $("login").classList.add("hidden");
      $("app").classList.remove("hidden");
      await loadAll();
    }else{
      $("app").classList.add("hidden");
      $("login").classList.remove("hidden");
      if(data.authenticated) notify("تم التحقق من الحساب. الواجهات التشغيلية ستتاح بعد اكتمال المرحلة الثالثة.");
    }
  }catch(_){
    $("app").classList.add("hidden");
    $("login").classList.remove("hidden");
    notify("تعذر الاتصال بخدمة تسجيل الدخول.");
  }
}


const resetTokenFromUrl = new URLSearchParams(window.location.hash.slice(1)).get("reset_token");
if(resetTokenFromUrl) showAuthView("resetView");
const savedTheme = localStorage.getItem("mintora-theme") || "auto";
document.querySelectorAll("[data-theme-pick]").forEach(item => item.classList.toggle("sel", item.dataset.themePick === savedTheme));
document.querySelectorAll("[data-theme-pick]").forEach(card => {
  const applyTheme = () => {
    const choice = card.dataset.themePick;
    const dark = choice === "dark" || (choice === "auto" && window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
    document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
    localStorage.setItem("mintora-theme", choice);
    document.querySelectorAll("[data-theme-pick]").forEach(item => item.classList.toggle("sel", item === card));
    const btn = document.getElementById("themeToggle");
    btn.querySelector(".theme-toggle-label").textContent = dark ? "الوضع الفاتح" : "الوضع الداكن";
    btn.querySelector(".theme-toggle-icon").textContent = dark ? "☀" : "☾";
    btn.setAttribute("aria-pressed", String(dark));
  };
  card.addEventListener("click", applyTheme);
  card.addEventListener("keydown", e => { if(e.key === "Enter" || e.key === " "){ e.preventDefault(); applyTheme(); } });
});
$("loadMoreTasksBtn").addEventListener("click", loadMoreTasks);
restoreOwnerSession();
