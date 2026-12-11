/* ReleaseHub frontend - no build step, no dependencies. */
'use strict';

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

const state = {
  auth: null,
  view: 'dashboard',
  projects: [],
  dashboard: null,
  releases: [],
  releasesTotal: 0,
  logs: [],
  settings: null,
  system: null,
  routeToken: 0,
  modal: null,
  lastUpdated: null,
  versionProjects: [],
  versionTotalProjects: 0,
  versionFilter: 'all',
  active: [],
  activeReleaseIds: new Set(),
  hasActive: false,
};

const PAGE_META = {
  dashboard: { eyebrow: 'DASHBOARD', title: '概览', subtitle: '实时追踪 GitHub Release，自动下载并归档' },
  projects: { eyebrow: 'PROJECTS', title: '项目监控', subtitle: '管理仓库、检查频率、资源过滤和归档策略' },
  versions: { eyebrow: 'VERSIONS', title: '版本库', subtitle: '浏览所有已发现版本，下载、回滚或固定重要归档' },
  logs: { eyebrow: 'ACTIVITY', title: '运行日志', subtitle: '查看检查、下载和系统操作记录' },
  settings: { eyebrow: 'SETTINGS', title: '设置', subtitle: 'GitHub 接入、代理、下载默认值与访问安全' },
};

const PROJECT_STATUS = {
  active: ['监控中', 'success'],
  paused: ['已暂停', 'muted'],
  error: ['异常', 'danger'],
  busy: ['处理中', 'info'],
};

const RELEASE_STATUS = {
  done: ['已保存', 'success'],
  empty: ['无附件', 'muted'],
  downloading: ['下载中', 'info'],
  available: ['待下载', 'warning'],
  ignored: ['历史版本', 'muted'],
  failed: ['失败', 'danger'],
  cancelled: ['已取消', 'muted'],
};

/* ------------------------------------------------------------------ utils */
function escapeHtml(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function icon(name, cls = '') {
  return `<svg class="icon ${cls}" aria-hidden="true"><use href="#i-${name}"></use></svg>`;
}

function fmtBytes(bytes, decimals = 1) {
  const value = Number(bytes || 0);
  if (!Number.isFinite(value) || value <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let index = 0;
  let number = value;
  while (number >= 1024 && index < units.length - 1) {
    number /= 1024;
    index += 1;
  }
  return `${index === 0 ? Math.round(number) : number.toFixed(decimals)} ${units[index]}`;
}

function fmtDate(iso, withTime = true) {
  if (!iso) return '—';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '—';
  const options = withTime
    ? { year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }
    : { year: 'numeric', month: '2-digit', day: '2-digit' };
  return new Intl.DateTimeFormat('zh-CN', options).format(date).replaceAll('/', '-');
}

function timeAgo(iso) {
  if (!iso) return '从未';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '—';
  const seconds = Math.floor((Date.now() - date.getTime()) / 1000);
  if (seconds < 0) return '刚刚';
  if (seconds < 45) return '刚刚';
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟前`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时前`;
  if (seconds < 86400 * 30) return `${Math.floor(seconds / 86400)} 天前`;
  return fmtDate(iso, false);
}

function fmtDuration(seconds) {
  const value = Math.max(0, Number(seconds || 0));
  if (value < 60) return `${Math.floor(value)} 秒`;
  if (value < 3600) return `${Math.floor(value / 60)} 分钟`;
  if (value < 86400) {
    const hours = Math.floor(value / 3600);
    const minutes = Math.floor((value % 3600) / 60);
    return minutes ? `${hours} 小时 ${minutes} 分` : `${hours} 小时`;
  }
  return `${Math.floor(value / 86400)} 天`;
}

function intervalLabel(seconds) {
  const value = Number(seconds || 0);
  if (value % 86400 === 0) return `${value / 86400} 天`;
  if (value % 3600 === 0) return `${value / 3600} 小时`;
  return `${Math.round(value / 60)} 分钟`;
}

function fmtSpeed(bytes) {
  const value = Number(bytes || 0);
  return value > 0 ? `${fmtBytes(value)}/s` : '';
}

function fmtEta(seconds) {
  const value = Number(seconds || 0);
  if (!Number.isFinite(value) || value <= 0) return '';
  if (value < 60) return `${Math.ceil(value)} 秒`;
  if (value < 3600) {
    const minutes = Math.floor(value / 60);
    const seconds = Math.ceil(value % 60);
    return `${minutes} 分 ${seconds} 秒`;
  }
  return fmtDuration(value);
}

function statusBadge(status, map = RELEASE_STATUS) {
  const meta = map[status] || [status || '未知', 'muted'];
  return `<span class="badge badge-${meta[1]}"><span class="badge-dot"></span>${escapeHtml(meta[0])}</span>`;
}

function projectStatusBadge(project) {
  const status = project.status || 'paused';
  let label = (PROJECT_STATUS[status] || [status, 'muted'])[0];
  let cls = (PROJECT_STATUS[status] || [status, 'muted'])[1];
  if (status === 'busy') {
    if (project.active?.cancelling) label = '取消中';
    else if (project.active?.paused) label = '下载暂停';
    else label = project.active?.state === 'checking' ? '检查中' : '处理中';
  }
  return `<span class="badge badge-${cls}"><span class="badge-dot"></span>${escapeHtml(label)}</span>`;
}

function downloadControlButtons(releaseId, paused = false, cancelling = false, allow = true) {
  if (!releaseId || !allow) return '';
  return `<div class="progress-controls">
    <button type="button" class="btn btn-xs" data-action="${paused ? 'resume-download' : 'pause-download'}" data-id="${releaseId}" ${cancelling ? 'disabled' : ''}>${paused ? '继续' : '暂停'}</button>
    <button type="button" class="btn btn-xs btn-danger" data-action="cancel-download" data-id="${releaseId}" ${cancelling ? 'disabled' : ''}>${cancelling ? '取消中' : '取消下载'}</button>
  </div>`;
}

function speedSummary(active) {
  const speed = Number(active?.speed || 0);
  const total = Number(active?.total || active?.total_size || 0);
  const downloaded = Number(active?.downloaded || active?.download_bytes || 0);
  const parts = [];
  if (speed > 0) parts.push(fmtSpeed(speed));
  if (speed > 0 && total > downloaded) {
    parts.push(`剩余 ${fmtEta((total - downloaded) / speed)}`);
  }
  return parts.join(' · ');
}

function cleanProgressText(value) {
  return String(value || '')
    .replace(/\s*·\s*[\d.]+\s*[KMGTP]?B\/s/gi, '')
    .trim();
}

function progressHtml(active) {
  if (!active || !active.state || active.state === 'idle') return '';
  if (active.state === 'checking' || active.state === 'queued') {
    return `<div class="progress-wrap"><div class="progress-meta"><span>${active.state === 'queued' ? '等待执行…' : '正在检查更新…'}</span></div><div class="progress indeterminate"><span></span></div></div>`;
  }
  const percent = Math.max(0, Math.min(100, Number(active.progress || 0)));
  const text = escapeHtml(cleanProgressText(active.text || active.progress_text) || '正在下载…');
  const speed = speedSummary(active);
  const controls = downloadControlButtons(
    active.release_id, Boolean(active.paused), Boolean(active.cancelling),
    percent < 94
  );
  return `<div class="progress-wrap"><div class="progress-meta"><span class="truncate">${text}</span><span class="progress-numbers">${speed ? `<span class="speed-pill">${escapeHtml(speed)}</span>` : ''}${percent}%</span></div><div class="progress"><span style="width:${percent}%"></span></div>${controls}</div>`;
}

function releaseProgressHtml(release) {
  if (!release) return '';
  const status = release.status || release.state;
  if (status !== 'downloading') return '';
  const percent = Math.max(0, Math.min(100, Number(release.progress || 0)));
  const text = cleanProgressText(release.text || release.progress_text) || '正在下载…';
  const speed = speedSummary({
    speed: release.speed ?? release.download_speed,
    total: release.total || release.total_size,
    downloaded: release.downloaded || release.download_bytes,
  });
  const controls = downloadControlButtons(
    release.id, Boolean(release.paused), Boolean(release.cancelling),
    percent < 94
  );
  return `<div class="release-progress"><div class="progress-meta"><span class="truncate">${escapeHtml(text)}</span><span class="progress-numbers">${speed ? `<span class="speed-pill">${escapeHtml(speed)}</span>` : ''}${percent}%</span></div><div class="progress"><span style="width:${percent}%"></span></div>${controls}</div>`;
}

function emptyState({ iconName = 'package', title, text, action = '' }) {
  return `<div class="empty"><div class="empty-icon">${icon(iconName, 'icon-lg')}</div><h3>${escapeHtml(title)}</h3><p>${escapeHtml(text)}</p>${action ? `<div class="actions">${action}</div>` : ''}</div>`;
}

function skeletonCards(count = 4) {
  return `<div class="projects-grid">${Array.from({ length: count }, () => '<div class="skeleton skeleton-block" style="height:175px"></div>').join('')}</div>`;
}

/* -------------------------------------------------------------------- api */
class ApiFailure extends Error {
  constructor(message, status, code) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function api(path, options = {}) {
  const opts = {
    method: options.method || 'GET',
    credentials: 'same-origin',
    headers: {
      Accept: 'application/json',
      'X-Requested-With': 'ReleaseHub',
      ...(options.headers || {}),
    },
    ...(options.signal ? { signal: options.signal } : {}),
  };
  if (options.body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(options.body);
  }
  let response;
  try {
    response = await fetch(path, opts);
  } catch (error) {
    throw new ApiFailure('网络连接失败，请检查服务是否运行', 0, 'network');
  }
  const text = await response.text();
  let data = {};
  if (text) {
    try {
      data = JSON.parse(text);
    } catch (error) {
      data = {};
    }
  }
  if (response.status === 401 && !options.noAuthRedirect) {
    handleSessionExpired();
    throw new ApiFailure(data.error || '登录已过期', 401, data.code);
  }
  if (!response.ok) {
    throw new ApiFailure(
      data.error || `请求失败（HTTP ${response.status}）`,
      response.status,
      data.code,
    );
  }
  return data;
}

/* ------------------------------------------------------------------- boot */
async function bootstrap() {
  applyStoredTheme();
  bindEvents();
  try {
    const status = await api('/api/auth/status', { noAuthRedirect: true });
    state.auth = status;
    $('#login-version').textContent = `v${status.version || '1.3.1'}`;
    $('#sidebar-version').textContent = `ReleaseHub v${status.version || '1.3.1'}`;
    const usernameInput = $('#login-username');
    if (usernameInput) usernameInput.value = status.username || 'admin';
    if (status.authenticated) {
      startApp();
    } else {
      showLogin();
    }
  } catch (error) {
    $('#boot').hidden = true;
    showLogin();
    $('#login-error').textContent = error.message;
    $('#login-error').hidden = false;
  }
}

function showLogin() {
  if (activeTimer) {
    clearTimeout(activeTimer);
    activeTimer = null;
  }
  $('#boot').hidden = true;
  $('#app-shell').hidden = true;
  $('#login-view').hidden = false;
  const usernameInput = $('#login-username');
  if (usernameInput) usernameInput.value = state.auth?.username || 'admin';
  setTimeout(() => $('#login-password')?.focus(), 60);
}

function startApp() {
  $('#boot').hidden = true;
  $('#login-view').hidden = true;
  $('#app-shell').hidden = false;
  const view = (location.hash.replace(/^#\/?/, '') || 'dashboard').split('?')[0];
  navigate(PAGE_META[view] ? view : 'dashboard', { updateHash: false });
  if (state.auth?.auth_disabled) {
    toast('访问控制已关闭，任何能访问端口的人都可以修改配置', 'warning', 7000);
  } else if (state.auth?.password_is_default) {
    toast('正在使用初始密码，请尽快在设置中修改', 'warning', 7000);
  }
  startPolling();
  startActivePolling();
}

function handleSessionExpired() {
  if (!state.auth?.authenticated) return;
  state.auth.authenticated = false;
  state.projects = [];
  state.releases = [];
  state.hasActive = false;
  state.activeReleaseIds = new Set();
  toast('登录已过期，请重新登录', 'warning');
  showLogin();
}

let pollTimer = null;
function startPolling() {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = setInterval(async () => {
    if (document.hidden || !state.auth?.authenticated) return;
    if ($('.modal-backdrop')) return;
    const active = document.activeElement;
    if (active && ['INPUT', 'TEXTAREA', 'SELECT'].includes(active.tagName)) return;
    if (state.view === 'dashboard') await loadDashboard(true);
    else if (state.view === 'projects') await loadProjects(true);
    else if (state.view === 'versions') await loadVersions(true);
    else if (state.view === 'logs' && $('#logs-auto')?.checked) await loadLogs(true);
  }, 6000);
}

let activeTimer = null;
let activeFetching = false;

function startActivePolling() {
  if (activeTimer) clearTimeout(activeTimer);
  const tick = async () => {
    if (document.hidden || !state.auth?.authenticated) {
      activeTimer = setTimeout(tick, 3000);
      return;
    }
    await refreshActiveProgress();
    if (!state.auth?.authenticated) return;
    activeTimer = setTimeout(tick, state.hasActive ? 1200 : 4000);
  };
  tick();
}

async function refreshActiveProgress() {
  if (activeFetching || !state.auth?.authenticated) return;
  activeFetching = true;
  const wasActive = state.hasActive;
  try {
    const data = await api('/api/active');
    const projects = data.projects || [];
    const releases = data.releases || [];
    state.active = projects;
    state.hasActive = projects.length > 0;

    projects.forEach((item) => {
      $$(`[data-project-progress="${item.project_id}"]`).forEach((el) => {
        el.innerHTML = progressHtml(item);
      });
      $$(`[data-project-badge="${item.project_id}"]`).forEach((el) => {
        el.innerHTML = projectStatusBadge({ status: 'busy', active: item });
      });
    });

    releases.forEach((item) => {
      $$(`[data-release-progress="${item.id}"]`).forEach((el) => {
        el.innerHTML = releaseProgressHtml(item);
      });
      const label = item.cancelling
        ? ['取消中', 'warning']
        : item.paused
          ? ['已暂停', 'info']
          : ['下载中', 'info'];
      $$(`[data-release-status="${item.id}"]`).forEach((el) => {
        el.className = `badge badge-${label[1]}`;
        el.innerHTML = `<span class="badge-dot"></span>${label[0]}`;
      });
    });

    state.activeReleaseIds = new Set(releases.map((item) => item.id));

    if (wasActive && !state.hasActive) {
      if (state.modal?.type === 'project') {
        refreshProjectDetail(state.modal.id).catch(() => {});
      } else {
        refreshCurrentView(true);
      }
    }
  } catch (error) {
    // 401 is handled by api(); transient network failures are ignored.
  } finally {
    activeFetching = false;
  }
}

/* ------------------------------------------------------------------- nav */
function navigate(view, { updateHash = true } = {}) {
  if (!PAGE_META[view]) view = 'dashboard';
  state.view = view;
  state.routeToken += 1;
  $$('.nav-item').forEach((item) => {
    item.classList.toggle('active', item.dataset.route === view);
  });
  const meta = PAGE_META[view];
  $('#page-eyebrow').textContent = meta.eyebrow;
  $('#page-title').textContent = meta.title;
  $('#page-subtitle').textContent = meta.subtitle;
  if (updateHash && location.hash !== `#/${view}`) {
    history.replaceState(null, '', `#/${view}`);
  }
  $('#view-root').innerHTML = skeletonPage(view);
  setActions('');
  refreshSystemStatus();
  loadCurrentView();
}

function refreshCurrentView(silent = false) {
  state.routeToken += 1;
  if (!silent) $('#view-root').innerHTML = skeletonPage(state.view);
  loadCurrentView(silent);
}

async function refreshSystemStatus() {
  try {
    const data = await api('/api/system');
    updateGlobalStatus(data.system);
    state.system = data;
  } catch (error) {
    // Status polling must never interrupt the active page.
  }
}

function loadCurrentView(silent = false) {
  if (state.view === 'dashboard') return loadDashboard(silent);
  if (state.view === 'projects') return loadProjects(silent);
  if (state.view === 'versions') return loadVersions(silent);
  if (state.view === 'settings') return loadSettings();
  if (state.view === 'logs') return loadLogs(silent);
  return Promise.resolve();
}

function skeletonPage(view) {
  if (view === 'settings') {
    return `<div class="settings-layout"><div class="settings-main">${'<div class="skeleton skeleton-block" style="height:210px"></div>'.repeat(3)}</div><div class="settings-side"><div class="skeleton skeleton-block" style="height:180px"></div></div></div>`;
  }
  if (view === 'versions' || view === 'logs') {
    return `<div class="skeleton skeleton-block" style="height:44px;max-width:520px"></div><div class="skeleton skeleton-block" style="height:380px"></div>`;
  }
  return `<div class="stats-grid">${'<div class="skeleton skeleton-block" style="height:112px"></div>'.repeat(4)}</div><div class="skeleton skeleton-block" style="height:320px"></div>`;
}

function setActions(html) {
  $('#page-actions').innerHTML = html;
}

function renderError(error) {
  $('#view-root').innerHTML = emptyState({
    iconName: 'alert',
    title: '加载失败',
    text: error.message || '请稍后重试',
    action: '<button class="btn btn-primary" data-action="retry">重新加载</button>',
  });
  setActions('');
}

function updateGlobalStatus(system) {
  const scheduler = system?.scheduler;
  const el = $('#global-status');
  const dot = $('#side-status-dot');
  const title = $('#side-status-title');
  const text = $('#side-status-text');
  let label = '监控运行中';
  let cls = 'live';
  if (!scheduler) {
    label = '状态未知';
    cls = 'warn';
  } else if (!scheduler.scheduler_enabled) {
    label = '调度器已关闭';
    cls = 'warn';
  } else if (!scheduler.scheduler_running) {
    label = '调度器未运行';
    cls = 'danger';
  }
  el.innerHTML = `<span class="status-dot ${cls}"></span><span>${escapeHtml(label)}</span>`;
  dot.className = `status-dot ${cls}`;
  title.textContent = '监控服务';
  text.textContent = label;
}

/* ---------------------------------------------------------------- dashboard */
async function loadDashboard(silent = false) {
  const token = state.routeToken;
  try {
    const data = await api('/api/dashboard');
    if (token !== state.routeToken || state.view !== 'dashboard') return;
    state.dashboard = data;
    state.projects = data.projects || [];
    state.lastUpdated = new Date();
    updateGlobalStatus(data.system);
    renderDashboard(data);
    if (!silent) {
      setActions(`
        <button class="btn btn-ghost" data-action="refresh-view">${icon('refresh')}<span class="label">刷新</span></button>
        <button class="btn btn-ghost" data-action="check-all">${icon('zap')}<span class="label">全部检查</span></button>
        <button class="btn btn-primary" data-action="open-add-project">${icon('plus')}<span class="label">添加项目</span></button>
      `);
    }
  } catch (error) {
    if (token === state.routeToken && !silent) renderError(error);
  }
}

function renderDashboard(data) {
  const stats = data.stats || {};
  const projects = data.projects || [];
  const releases = data.recent_releases || [];
  const logs = data.logs || [];
  const disk = data.disk || {};
  const scheduler = data.system?.scheduler || {};
  const rate = scheduler.rate_limit || {};
  const storagePercent = disk.total ? Math.min(100, Math.round((disk.used / disk.total) * 100)) : 0;
  const activeLabel = !scheduler.scheduler_enabled
    ? '已关闭'
    : scheduler.scheduler_running
      ? '运行中'
      : '未运行';

  let html = `
    <div class="stats-grid">
      <div class="stat-card">
        <div class="stat-top"><span>监控项目</span><span class="stat-icon">${icon('projects')}</span></div>
        <div class="stat-value">${stats.projects || 0}<small>个</small></div>
        <div class="stat-meta">${stats.enabled_projects || 0} 个正在自动检查</div>
      </div>
      <div class="stat-card">
        <div class="stat-top"><span>已保存版本</span><span class="stat-icon cyan">${icon('versions')}</span></div>
        <div class="stat-value">${stats.versions || 0}<small>个</small></div>
        <div class="stat-meta">${stats.available || 0} 个待下载 · ${stats.failed || 0} 个失败</div>
      </div>
      <div class="stat-card">
        <div class="stat-top"><span>归档占用</span><span class="stat-icon green">${icon('archive')}</span></div>
        <div class="stat-value">${fmtBytes(stats.storage_bytes)}</div>
        <div class="stat-meta">磁盘剩余 ${fmtBytes(disk.free)}</div>
      </div>
      <div class="stat-card">
        <div class="stat-top"><span>调度状态</span><span class="stat-icon amber">${icon('activity')}</span></div>
        <div class="stat-value" style="font-size:22px">${escapeHtml(activeLabel)}</div>
        <div class="stat-meta">${rate.remaining != null ? `GitHub API 剩余 ${rate.remaining} 次` : '等待首次检查'}</div>
      </div>
    </div>`;

  if (!projects.length) {
    html += emptyState({
      iconName: 'projects',
      title: '还没有监控任何项目',
      text: '添加一个 GitHub 仓库，ReleaseHub 会定时检查新版本并自动下载归档。',
      action: `<button class="btn btn-primary" data-action="open-add-project">${icon('plus')}添加第一个项目</button>`,
    });
    $('#view-root').innerHTML = html;
    return;
  }

  const recentSection = releases.length ? `
    <section class="panel">
      <div class="panel-head">
        <div><h3>最近版本</h3><p>刚刚归档或发现的 Release</p></div>
        <button class="btn btn-ghost btn-sm" data-route="versions">打开版本库 ${icon('arrow-right')}</button>
      </div>
      <div class="panel-body flush">
        <div class="table-wrap" style="border-left:0;border-right:0;border-bottom:0"><table class="data compact-table"><thead><tr><th>版本</th><th>项目</th><th>状态</th><th>大小</th><th></th></tr></thead><tbody>
          ${releases.map((release) => releaseRow(release, { compact: true, showDate: false, minimal: true })).join('')}
        </tbody></table></div>
      </div>
    </section>` : '';

  html += `<div class="dashboard-grid">
    <div class="dashboard-main">
      <div class="panel">
        <div class="panel-head">
          <div><h3>项目动态</h3><p>最近检查的仓库与当前状态</p></div>
          <button class="btn btn-ghost btn-sm" data-route="projects">全部项目 ${icon('arrow-right')}</button>
        </div>
        <div class="panel-body tight">
          ${projects.map(projectMini).join('')}
        </div>
      </div>
      ${recentSection}
    </div>
    <div class="dashboard-side">
      <div class="panel">
        <div class="panel-head"><div><h3>存储空间</h3><p>归档数据所在磁盘</p></div>${icon('hard-drive', 'muted')}</div>
        <div class="panel-body">
          <div class="storage-bar"><span style="width:${storagePercent}%"></span></div>
          <div class="storage-meta"><span>已用 ${fmtBytes(disk.used)} / ${fmtBytes(disk.total)}</span><span>${storagePercent}%</span></div>
          <div class="kv-list" style="margin-top:14px">
            <div class="kv"><span>归档文件</span><strong>${fmtBytes(disk.data_bytes)}</strong></div>
            <div class="kv"><span>可用空间</span><strong>${fmtBytes(disk.free)}</strong></div>
          </div>
        </div>
      </div>
      <div class="panel">
        <div class="panel-head"><div><h3>最近活动</h3><p>系统与下载事件</p></div><button class="btn btn-ghost btn-sm" data-route="logs">日志 ${icon('arrow-right')}</button></div>
        <div class="panel-body">
          ${logs.length ? `<div class="activity">${logs.slice(0, 6).map(activityItem).join('')}</div>` : '<p class="muted" style="font-size:12px">暂无活动记录</p>'}
        </div>
      </div>
    </div>
  </div>`;
  $('#view-root').innerHTML = html;
}

function projectMini(project) {
  const initial = (project.display_name || project.repo || '?').slice(0, 1).toUpperCase();
  const active = project.status === 'busy';
  return `<div class="project-mini" data-action="open-project" data-id="${project.id}" role="button" tabindex="0">
    <div class="mini-mark">${escapeHtml(initial)}</div>
    <div class="project-mini-main"><strong>${escapeHtml(project.display_name)}</strong><span>${escapeHtml(project.full_name)}</span></div>
    <div class="project-mini-side"><strong>${escapeHtml(project.latest_tag || '—')}</strong><span>${active ? '处理中…' : timeAgo(project.last_checked_at)}</span></div>
  </div>`;
}

function activityItem(log) {
  const level = ['success', 'warning', 'error', 'info'].includes(log.level) ? log.level : 'info';
  return `<div class="activity-item">
    <span class="activity-dot ${level}"></span>
    <div class="activity-main"><p>${escapeHtml(log.message)}</p><span>${log.project_name ? `${escapeHtml(log.project_name)} · ` : ''}${fmtDate(log.ts)}</span></div>
  </div>`;
}

/* ----------------------------------------------------------------- projects */
async function loadProjects(silent = false) {
  const token = state.routeToken;
  try {
    const data = await api('/api/projects');
    if (token !== state.routeToken || state.view !== 'projects') return;
    state.projects = data.items || [];
    renderProjectsPage(silent);
  } catch (error) {
    if (token === state.routeToken && !silent) renderError(error);
  }
}

function renderProjectsPage(silent = false) {
  const projects = state.projects;
  const currentSearch = $('#project-search')?.value || '';
  const currentFilter = $('#project-status')?.value || 'all';
  if (!silent || !$('#projects-grid')) {
    setActions(`
      <button class="btn btn-ghost" data-action="refresh-view">${icon('refresh')}<span class="label">刷新</span></button>
      <button class="btn btn-primary" data-action="open-add-project">${icon('plus')}<span class="label">添加项目</span></button>
    `);
    $('#view-root').innerHTML = `
      <div class="toolbar">
        <div class="toolbar-group">
          <label class="search-box">${icon('search')}<input id="project-search" type="search" placeholder="搜索项目或标签…" value="${escapeHtml(currentSearch)}"></label>
          <select id="project-status" class="select-sm">
            <option value="all">全部状态</option>
            <option value="active">监控中</option>
            <option value="busy">处理中</option>
            <option value="paused">已暂停</option>
            <option value="error">异常</option>
          </select>
        </div>
        <div class="toolbar-group"><span class="muted" id="project-count" style="font-size:12px"></span></div>
      </div>
      <div id="projects-grid"></div>`;
    const search = $('#project-search');
    const filter = $('#project-status');
    if (search) search.value = currentSearch;
    if (filter) filter.value = currentFilter;
  }
  $('#project-count').textContent = `${projects.length} 个项目`;
  renderProjectGrid();
}

function renderProjectGrid() {
  const query = ($('#project-search')?.value || '').trim().toLowerCase();
  const filter = $('#project-status')?.value || 'all';
  const filtered = state.projects.filter((project) => {
    if (filter !== 'all' && project.status !== filter) return false;
    if (!query) return true;
    return [project.display_name, project.full_name, project.latest_tag]
      .join(' ')
      .toLowerCase()
      .includes(query);
  });
  const grid = $('#projects-grid');
  if (!grid) return;
  if (!state.projects.length) {
    grid.innerHTML = emptyState({
      iconName: 'projects',
      title: '还没有项目',
      text: '添加 GitHub 仓库后，ReleaseHub 会自动检查 Release 并按策略下载归档。',
      action: `<button class="btn btn-primary" data-action="open-add-project">${icon('plus')}添加项目</button>`,
    });
    return;
  }
  if (!filtered.length) {
    grid.innerHTML = emptyState({ iconName: 'search', title: '没有匹配的项目', text: '换一个关键词或状态过滤试试。' });
    return;
  }
  grid.innerHTML = `<div class="projects-grid">${filtered.map(projectCard).join('')}</div>`;
}

function projectCard(project) {
  const initial = (project.display_name || project.repo || '?').slice(0, 1).toUpperCase();
  const active = project.active || {};
  const busy = project.status === 'busy';
  const actionLabel = project.enabled ? '暂停' : '恢复';
  return `<article class="project-card ${project.status === 'error' ? 'has-error' : ''}">
    <div class="project-card-top">
      <div class="project-avatar">${escapeHtml(initial)}</div>
      <div class="project-ident">
        <h3><button type="button" class="link-button" data-action="open-project" data-id="${project.id}">${escapeHtml(project.display_name)}</button></h3>
        <a href="${escapeHtml(project.url)}" target="_blank" rel="noopener noreferrer">${icon('github')}<span>${escapeHtml(project.full_name)}</span></a>
      </div>
      <button class="icon-btn" data-action="open-edit-project" data-id="${project.id}" title="编辑项目" aria-label="编辑项目">${icon('edit')}</button>
    </div>
    <div class="project-badges">
      <span data-project-badge="${project.id}">${projectStatusBadge(project)}</span>
      ${project.include_prerelease ? '<span class="badge badge-accent">含预发布</span>' : ''}
      ${project.auto_download ? '' : '<span class="badge badge-muted">手动下载</span>'}
      ${project.latest_tag ? `<span class="tag-chip">${icon('tag')}${escapeHtml(project.latest_tag)}</span>` : ''}
    </div>
    <div class="project-metrics">
      <div class="metric"><span>已保存</span><strong>${project.version_count} 个版本</strong></div>
      <div class="metric"><span>占用</span><strong>${fmtBytes(project.storage_bytes)}</strong></div>
      <div class="metric"><span>检查间隔</span><strong>${intervalLabel(project.check_interval)}</strong></div>
    </div>
    <div data-project-progress="${project.id}">${busy ? progressHtml(active) : ''}</div>
    ${project.last_error ? `<div class="error-strip">${escapeHtml(project.last_error)}</div>` : ''}
    <div class="project-foot">
      <span class="muted">${icon('clock', 'icon-sm')}${busy ? '任务进行中' : `上次检查 ${timeAgo(project.last_checked_at)}`}</span>
      <div class="project-actions">
        <button class="icon-btn" data-action="check-project" data-id="${project.id}" title="立即检查" aria-label="立即检查" ${busy ? 'disabled' : ''}>${icon('refresh')}</button>
        ${busy ? '' : `<button class="icon-btn" data-action="toggle-project" data-id="${project.id}" title="${actionLabel}" aria-label="${actionLabel}">${icon(project.enabled ? 'pause' : 'play')}</button>`}
        <button class="btn btn-sm btn-ghost" data-action="open-project" data-id="${project.id}">${icon('versions')}版本</button>
      </div>
    </div>
  </article>`;
}

/* ------------------------------------------------------------- project modal */
function openProjectModal(project = null) {
  const isEdit = Boolean(project);
  const interval = project?.check_interval || 3600;
  const tokenHint = project?.token_set ? `已设置 ${project.token_hint}，留空保持不变` : '可选：私有仓库或提高 API 限额';
  openModal({
    eyebrow: isEdit ? 'EDIT PROJECT' : 'NEW PROJECT',
    title: isEdit ? '编辑项目设置' : '添加 GitHub 项目',
    subtitle: isEdit ? project.full_name : '输入仓库地址，ReleaseHub 会立即执行首次检查',
    size: 'md',
    body: `
      <form id="project-form" class="form-section" novalidate>
        <input type="hidden" id="project-id" value="${project?.id || ''}">
        <div id="project-form-error" class="form-error" hidden></div>
        <div class="form-grid">
          <label class="field span-2">
            <span class="field-label">GitHub 仓库 <small>owner/repo 或完整链接</small></span>
            <span class="input-wrap">${icon('github', 'input-icon')}<input id="project-repo" class="input" placeholder="例如: microsoft/vscode 或 https://github.com/microsoft/vscode" value="${escapeHtml(project?.full_name || '')}" ${isEdit ? 'disabled' : 'required'} autocomplete="off"></span>
          </label>
          <label class="field">
            <span class="field-label">显示名称 <small>可选</small></span>
            <input id="project-name" class="input" placeholder="默认使用仓库名" value="${escapeHtml(project?.display_name || '')}" maxlength="80">
          </label>
          <label class="field">
            <span class="field-label">检查间隔 <small>秒</small></span>
            <input id="project-interval" class="input" type="number" min="60" max="604800" step="60" value="${interval}">
            <span class="form-note">最短 60 秒。未配置 Token 时建议不低于 1 小时。</span>
          </label>
          <div class="field span-2">
            <span class="field-label">快捷间隔</span>
            <div class="actions">
              ${[[900, '15 分钟'], [3600, '1 小时'], [21600, '6 小时'], [43200, '12 小时'], [86400, '24 小时']].map(([seconds, label]) => `<button type="button" class="btn btn-sm" data-action="set-interval" data-seconds="${seconds}">${label}</button>`).join('')}
            </div>
          </div>
        </div>

        <div class="form-grid">
          <div class="switch-row">
            <div class="switch-copy"><strong>自动下载新版本</strong><span>发现符合条件的 Release 后立即下载</span></div>
            <label class="switch"><input type="checkbox" id="project-auto" ${project?.auto_download !== false ? 'checked' : ''}><span></span></label>
          </div>
          <div class="switch-row">
            <div class="switch-copy"><strong>包含预发布版本</strong><span>同时监控 prerelease</span></div>
            <label class="switch"><input type="checkbox" id="project-prerelease" ${project?.include_prerelease ? 'checked' : ''}><span></span></label>
          </div>
        </div>

        <div class="form-grid">
          <div class="field">
            <span class="field-label">归档格式</span>
            <div class="segmented">
              <label><input type="radio" name="project-format" value="zip" ${(!project || project.archive_format === 'zip') ? 'checked' : ''}><span>ZIP</span></label>
              <label><input type="radio" name="project-format" value="tar.gz" ${project?.archive_format === 'tar.gz' ? 'checked' : ''}><span>TAR.GZ</span></label>
            </div>
          </div>
          <label class="field">
            <span class="field-label">保留版本数 <small>0 = 不限制，固定/当前版本始终保留</small></span>
            <input id="project-keep" class="input" type="number" min="0" max="100" value="${project?.keep_versions ?? 5}">
          </label>
        </div>

        <details ${isEdit ? 'open' : ''}>
          <summary class="field-label" style="cursor:pointer;padding:4px 0">高级选项：资源过滤与 Token</summary>
          <div class="form-grid" style="margin-top:14px">
            <label class="field">
              <span class="field-label">只下载匹配的文件 <small>每行/逗号分隔，如 *.zip</small></span>
              <textarea id="project-include" class="input" placeholder="留空表示全部附件&#10;*.zip&#10;*linux-arm64*">${escapeHtml(project?.asset_include || '')}</textarea>
            </label>
            <label class="field">
              <span class="field-label">排除匹配的文件 <small>优先级高于包含规则</small></span>
              <textarea id="project-exclude" class="input" placeholder="例如: *windows*&#10;*.sha256">${escapeHtml(project?.asset_exclude || '')}</textarea>
            </label>
            <label class="field span-2">
              <span class="field-label">专属 GitHub Token <small>可选，覆盖全局设置</small></span>
              <input id="project-token" class="input" type="password" placeholder="${escapeHtml(tokenHint)}" autocomplete="new-password">
              ${isEdit && project.token_set ? `<label class="inline" style="font-size:11.5px;color:var(--muted)"><input type="checkbox" id="project-clear-token"> 清除该项目的专属 Token</label>` : ''}
            </label>
          </div>
        </details>
      </form>`,
    footer: `
      ${isEdit ? `<button type="button" class="btn btn-danger btn-sm" data-action="delete-project" data-id="${project.id}">${icon('trash')}删除项目</button>` : '<span></span>'}
      <div class="modal-foot-right">
        <button type="button" class="btn btn-ghost" data-action="close-modal">取消</button>
        <button type="submit" form="project-form" class="btn btn-primary" id="project-save">${isEdit ? '保存更改' : '添加并检查'}</button>
      </div>`,
    onMount: () => setTimeout(() => (!isEdit && $('#project-repo'))?.focus(), 50),
  });
}

async function saveProject(form) {
  const id = $('#project-id')?.value;
  const isEdit = Boolean(id);
  const errorBox = $('#project-form-error');
  const saveButton = $('#project-save');
  errorBox.hidden = true;
  const interval = Number($('#project-interval').value || 3600);
  if (!Number.isFinite(interval) || interval < 60) {
    errorBox.textContent = '检查间隔不能小于 60 秒';
    errorBox.hidden = false;
    return;
  }
  const body = {
    display_name: $('#project-name').value.trim(),
    include_prerelease: $('#project-prerelease').checked,
    auto_download: $('#project-auto').checked,
    archive_format: $('input[name="project-format"]:checked')?.value || 'zip',
    keep_versions: Number($('#project-keep').value || 0),
    check_interval: interval,
    asset_include: $('#project-include').value.trim(),
    asset_exclude: $('#project-exclude').value.trim(),
  };
  const token = $('#project-token')?.value.trim();
  if (token) body.token = token;
  if ($('#project-clear-token')?.checked) body.clear_token = true;
  if (!isEdit) {
    body.repo = $('#project-repo').value.trim();
    if (!body.repo) {
      errorBox.textContent = '请输入 GitHub 仓库';
      errorBox.hidden = false;
      return;
    }
  }
  try {
    saveButton.disabled = true;
    saveButton.textContent = isEdit ? '保存中…' : '添加中…';
    if (isEdit) {
      await api(`/api/projects/${encodeURIComponent(id)}`, { method: 'PATCH', body });
      toast('项目设置已保存', 'success');
    } else {
      await api('/api/projects', { method: 'POST', body });
      toast('项目已添加，正在执行首次检查', 'success');
    }
    closeModal();
    refreshCurrentView(true);
  } catch (error) {
    errorBox.textContent = error.message;
    errorBox.hidden = false;
    saveButton.disabled = false;
    saveButton.textContent = isEdit ? '保存更改' : '添加并检查';
  }
}

async function deleteProject(id) {
  const confirmed = await askConfirm({
    title: '删除监控项目？',
    message: '项目配置、版本记录和本地归档文件都会被删除，此操作不可恢复。',
    confirmText: '确认删除',
    danger: true,
  });
  if (!confirmed) return;
  try {
    await api(`/api/projects/${encodeURIComponent(id)}?delete_files=true`, { method: 'DELETE' });
    closeModal();
    toast('项目已删除', 'success');
    refreshCurrentView(true);
  } catch (error) {
    toast(error.message, 'error');
  }
}

/* -------------------------------------------------------------- project detail */
async function openProjectDetail(projectId) {
  try {
    const [projectData, releaseData] = await Promise.all([
      api(`/api/projects/${encodeURIComponent(projectId)}`),
      api(`/api/projects/${encodeURIComponent(projectId)}/releases?limit=300`),
    ]);
    const project = projectData.project;
    openModal({
      eyebrow: 'PROJECT VERSIONS',
      title: project.display_name,
      subtitle: project.full_name,
      size: 'lg',
      body: `<div id="project-detail-content">${projectDetailContent(project, releaseData.items || [], releaseData.total || 0)}</div>`,
      footer: `
        <button type="button" class="btn btn-ghost btn-sm" data-action="open-edit-project" data-id="${project.id}">${icon('edit')}编辑设置</button>
        <div class="modal-foot-right">
          <button type="button" class="btn btn-ghost" data-action="modal-refresh" data-id="${project.id}">${icon('refresh')}刷新</button>
          <button type="button" class="btn btn-primary" data-action="check-project" data-id="${project.id}">${icon('zap')}立即检查</button>
        </div>`,
    });
    state.modal = { type: 'project', id: project.id };
  } catch (error) {
    toast(error.message, 'error');
  }
}

function projectDetailContent(project, releases, total) {
  const active = project.active || {};
  const current = releases.find((release) => release.is_current);
  return `
    <div class="project-detail-summary">
      <div class="summary-item"><span>状态</span><div style="margin-top:4px" data-project-badge="${project.id}">${projectStatusBadge(project)}</div></div>
      <div class="summary-item"><span>当前版本</span><strong class="mono">${escapeHtml(current?.tag || project.latest_tag || '—')}</strong></div>
      <div class="summary-item"><span>已保存</span><strong>${project.version_count} 个 · ${fmtBytes(project.storage_bytes)}</strong></div>
      <div class="summary-item"><span>下次检查</span><strong>${project.next_check_at ? fmtDate(project.next_check_at) : '—'}</strong></div>
    </div>
    <div class="modal-section" data-project-progress="${project.id}">${active.state && active.state !== 'idle' ? progressHtml(active) : ''}</div>
    <div class="modal-toolbar">
      <div class="inline">${icon('versions')}<strong style="font-size:12px">版本历史</strong><span class="badge badge-muted">${total}</span></div>
      <span class="muted" style="font-size:11px">固定与当前版本不会被保留策略清理</span>
    </div>
    <div class="modal-section flush">
      ${releases.length ? `<div class="table-wrap" style="border:0;border-radius:0"><table class="data"><thead><tr><th>版本</th><th>状态</th><th>发布时间</th><th>大小</th><th class="cell-actions">操作</th></tr></thead><tbody>${releases.map((release) => releaseRow(release, { showProject: false })).join('')}</tbody></table></div>` : emptyState({ iconName: 'versions', title: '暂无版本记录', text: '检查完成后，发现的 Release 会显示在这里。' })}
    </div>`;
}

async function refreshProjectDetail(projectId) {
  const [projectData, releaseData] = await Promise.all([
    api(`/api/projects/${encodeURIComponent(projectId)}`),
    api(`/api/projects/${encodeURIComponent(projectId)}/releases?limit=300`),
  ]);
  const content = $('#project-detail-content');
  if (content) {
    content.innerHTML = projectDetailContent(projectData.project, releaseData.items || [], releaseData.total || 0);
  }
  const updated = state.projects.find((item) => item.id === Number(projectId));
  if (updated) Object.assign(updated, projectData.project);
  refreshCurrentView(true);
}

/* ----------------------------------------------------------------- releases */
function releaseRow(release, { compact = false, showProject = true, showDate = true, minimal = false } = {}) {
  const statusMeta = RELEASE_STATUS[release.status] || [release.status, 'muted'];
  const status = release.status;
  const percent = Math.max(0, Math.min(100, release.progress || 0));
  const progress = status === 'downloading'
    ? `<div class="release-progress" data-release-progress="${release.id}">${releaseProgressHtml(release)}</div>`
    : '';
  const detailButton = `<button class="icon-btn" data-action="release-detail" data-id="${release.id}" title="详情" aria-label="详情">${icon('info')}</button>`;
  let primary = '';
  if (status === 'done' && release.archive_available) {
    primary = `<a class="btn btn-sm btn-success" href="${escapeHtml(release.download_url)}" title="下载归档">${icon('download')}${compact ? '' : '下载'}</a>`;
  } else if (['available', 'ignored', 'failed', 'cancelled'].includes(status)) {
    primary = `<button class="btn btn-sm" data-action="download-release" data-id="${release.id}" title="下载此版本">${icon('download')}${compact ? '' : '下载'}</button>`;
  } else if (status === 'empty') {
    primary = `<span class="muted" style="font-size:10px">无附件</span>`;
  }
  if (release.has_update) {
    primary = `<button class="btn btn-sm btn-warning" data-action="download-release" data-id="${release.id}" title="资源文件有更新，重新下载">${icon('refresh')}${compact ? '' : '更新'}</button>`;
  }
  const pinButton = status !== 'downloading'
    ? `<button class="icon-btn ${release.pinned ? 'active' : ''}" data-action="pin-release" data-id="${release.id}" title="${release.pinned ? '取消固定' : '固定版本'}" aria-label="${release.pinned ? '取消固定' : '固定版本'}" style="${release.pinned ? 'color:var(--warning)' : ''}">${icon('pin')}</button>`
    : '';
  const activateButton = release.can_activate
    ? `<button class="icon-btn" data-action="activate-release" data-id="${release.id}" title="设为当前版本" aria-label="设为当前版本">${icon('undo')}</button>`
    : '';
  const deleteButton = release.can_delete
    ? `<button class="icon-btn danger" data-action="delete-release" data-id="${release.id}" title="${release.pinned ? '请先取消固定' : '删除版本'}" aria-label="删除版本" ${release.pinned ? 'disabled' : ''}>${icon('trash')}</button>`
    : '';
  const name = release.name && release.name !== release.tag ? escapeHtml(release.name) : '';
  return `<tr class="${status === 'downloading' ? 'row-downloading' : ''}">
    <td>
      <div class="release-tag"><span class="tag-dot ${release.is_current ? 'current' : ''}"></span><div style="min-width:0">
        <div class="cell-title mono truncate" style="max-width:220px">${escapeHtml(release.tag)}</div>
        <div class="cell-sub">${release.is_current ? '<span class="badge badge-success" style="margin-right:4px">当前</span>' : ''}${release.pinned ? '<span class="badge badge-warning" style="margin-right:4px">固定</span>' : ''}${release.has_update ? '<span class="badge badge-warning" style="margin-right:4px">文件有更新</span>' : ''}${name ? escapeHtml(name) : (release.prerelease ? '<span class="badge badge-accent">预发布</span>' : '')}</div>
      </div></div>
    </td>
    ${showProject ? `<td><div class="cell-title" style="font-size:11.5px">${escapeHtml(release.project_name || '')}</div><div class="cell-sub mono">${escapeHtml(release.owner ? `${release.owner}/${release.repo}` : '')}</div></td>` : ''}
    <td><span class="badge badge-${statusMeta[1]}" data-release-status="${release.id}"><span class="badge-dot"></span>${escapeHtml(statusMeta[0])}</span>${progress}${status === 'failed' && release.error ? `<div class="cell-sub truncate" style="max-width:190px" title="${escapeHtml(release.error)}">${escapeHtml(release.error)}</div>` : ''}</td>
    ${showDate ? `<td><span style="font-size:11px">${fmtDate(release.published_at || release.discovered_at)}</span></td>` : ''}
    <td><span class="mono-sm">${release.archive_size ? fmtBytes(release.archive_size) : release.total_size ? fmtBytes(release.total_size) : '—'}</span></td>
    <td class="cell-actions"><div class="actions" style="justify-content:flex-end;gap:3px">${detailButton}${primary}${minimal ? '' : pinButton + activateButton + deleteButton}</div></td>
  </tr>`;
}

async function openReleaseDetail(releaseId) {
  try {
    const { release } = await api(`/api/releases/${encodeURIComponent(releaseId)}`);
    const archiveMode = release.files_mode === 'archive';
    const files = archiveMode ? (release.archive_files || []) : (release.online_files || []);
    const fileItems = files.map((asset) => {
      const size = asset.size ? fmtBytes(asset.size) : '—';
      const meta = archiveMode ? `${size}${asset.sha256 ? ` · ${escapeHtml(String(asset.sha256).slice(0, 12))}` : ''}` : size;
      const label = `${icon(asset.source ? 'github' : 'package', 'icon-sm')} ${escapeHtml(asset.name)}${asset.source ? ' <small class="muted">源码</small>' : ''}`;
      const content = `<span>${label}</span><code>${meta}</code>`;
      return asset.download_url
        ? `<a class="asset-item" href="${escapeHtml(asset.download_url)}" target="_blank" rel="noopener noreferrer">${content}</a>`
        : `<div class="asset-item">${content}</div>`;
    }).join('');
    openModal({
      eyebrow: 'RELEASE DETAIL',
      title: release.tag,
      subtitle: `${release.project_name} · GitHub Release #${release.github_release_id}`,
      size: 'lg',
      body: `
        <div class="modal-section">
          <div class="release-detail-grid">
            <div class="kv"><span>状态</span><strong>${statusBadge(release.status)}</strong></div>
            <div class="kv"><span>项目</span><strong>${escapeHtml(release.project_name)}</strong></div>
            <div class="kv"><span>发布时间</span><strong>${fmtDate(release.published_at)}</strong></div>
            <div class="kv"><span>归档时间</span><strong>${fmtDate(release.completed_at)}</strong></div>
            <div class="kv"><span>归档大小</span><strong>${fmtBytes(release.archive_size)}</strong></div>
            <div class="kv"><span>原始文件</span><strong>${release.asset_count} 个 · ${fmtBytes(release.total_size)}</strong></div>
            <div class="kv"><span>压缩格式</span><strong>${escapeHtml(release.archive_format || '—')}</strong></div>
            <div class="kv"><span>修订</span><strong>r${release.revision}</strong></div>
          </div>
          <div class="kv" style="margin-top:14px"><span>SHA-256</span><strong class="copy-line"><code>${escapeHtml(release.checksum || '—')}</code>${release.checksum ? `<button class="icon-btn" data-action="copy-text" data-copy="${escapeHtml(release.checksum)}" title="复制">${icon('copy')}</button>` : ''}</strong></div>
          ${release.status === 'downloading' ? `<div style="margin-top:14px" data-release-progress="${release.id}">${releaseProgressHtml(release)}</div>` : ''}
          ${release.error ? `<div class="note danger" style="margin-top:14px">${escapeHtml(release.error)}</div>` : ''}
          ${release.has_update ? '<div class="note warning" style="margin-top:14px">GitHub 上的附件已变化，建议重新下载以更新归档。</div>' : ''}
          ${release.body ? `<div class="release-body">${escapeHtml(release.body)}</div>` : ''}
        </div>
        <div class="modal-section">
          <div class="field-label">${archiveMode ? '归档内文件' : '在线文件'} <small>${files.length} 个</small></div>
          ${archiveMode ? '' : '<p class="muted" style="font-size:11px;line-height:1.6;margin:0 0 8px">该版本尚未下载，以下为 GitHub Release 在线文件；下载归档时会自动包含源码。</p>'}
          <div class="asset-list">
            ${fileItems || `<p class="muted" style="font-size:11.5px">${archiveMode ? '归档内暂无文件记录' : 'GitHub Release 暂无附件'}</p>`}
          </div>
        </div>`,
      footer: `
        <div class="actions">
          ${release.archive_available ? `<a class="btn btn-success btn-sm" href="${escapeHtml(release.download_url)}">${icon('download')}下载归档</a>` : ''}
          ${!release.archive_available && ['available', 'ignored', 'failed', 'cancelled'].includes(release.status) ? `<button class="btn btn-primary btn-sm" data-action="download-release" data-id="${release.id}">${icon('download')}下载此版本（含源码）</button>` : ''}
          ${release.status !== 'downloading' ? `<button class="btn btn-ghost btn-sm" data-action="pin-release" data-id="${release.id}">${icon('pin')}${release.pinned ? '取消固定' : '固定版本'}</button>` : ''}
          ${release.can_delete ? `<button class="btn btn-ghost btn-sm" data-action="delete-release" data-id="${release.id}" ${release.pinned ? 'disabled title="请先取消固定"' : 'title="删除版本"'}>${icon('trash')}删除</button>` : ''}
          ${release.html_url ? `<a class="btn btn-ghost btn-sm" href="${escapeHtml(release.html_url)}" target="_blank" rel="noopener noreferrer">${icon('github')}在 GitHub 查看</a>` : ''}
        </div>
        <div class="modal-foot-right"><button type="button" class="btn btn-ghost" data-action="close-modal">关闭</button></div>`,
    });
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function downloadRelease(id) {
  try {
    await api(`/api/releases/${encodeURIComponent(id)}/download`, { method: 'POST', body: {} });
    toast('下载任务已加入队列，版本已自动固定', 'success');
    setTimeout(() => refreshCurrentView(true), 700);
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function pauseDownload(id) {
  try {
    await api(`/api/releases/${encodeURIComponent(id)}/download/pause`, { method: 'POST', body: {} });
    toast('下载已暂停', 'info');
    await refreshActiveProgress();
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function resumeDownload(id) {
  try {
    await api(`/api/releases/${encodeURIComponent(id)}/download/resume`, { method: 'POST', body: {} });
    toast('下载已继续', 'success');
    await refreshActiveProgress();
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function cancelDownload(id) {
  const confirmed = await askConfirm({
    title: '取消这次下载？',
    message: '临时文件会清理。如果正在更新已有版本，旧归档会保留；下载记录会标为“已取消”。',
    confirmText: '取消下载',
    danger: true,
  });
  if (!confirmed) return;
  try {
    await api(`/api/releases/${encodeURIComponent(id)}/download/cancel`, { method: 'POST', body: {} });
    toast('正在取消下载…', 'warning');
    setTimeout(() => refreshActiveProgress(), 500);
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function pinRelease(id) {
  try {
    const modalOpen = Boolean($('#modal-root')?.querySelector('.modal'));
    const { release } = await api(`/api/releases/${encodeURIComponent(id)}`);
    await api(`/api/releases/${encodeURIComponent(id)}/pin`, { method: 'POST', body: { pinned: !release.pinned } });
    toast(release.pinned ? '已取消固定' : '版本已固定，不会被自动清理', 'success');
    if (modalOpen) await openReleaseDetail(id);
    else refreshCurrentView(true);
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function activateRelease(id) {
  const confirmed = await askConfirm({
    title: '切换当前版本？',
    message: '当前版本标记将切换到该 Release，已保存的归档文件不会移动。',
    confirmText: '设为当前',
  });
  if (!confirmed) return;
  try {
    await api(`/api/releases/${encodeURIComponent(id)}/activate`, { method: 'POST', body: {} });
    toast('当前版本已切换', 'success');
    refreshCurrentView(true);
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function deleteRelease(id) {
  const confirmed = await askConfirm({
    title: '删除版本归档？',
    message: '归档文件与版本记录将被永久删除，此操作不可恢复。固定版本需要先取消固定。',
    confirmText: '删除版本',
    danger: true,
  });
  if (!confirmed) return;
  try {
    await api(`/api/releases/${encodeURIComponent(id)}`, { method: 'DELETE' });
    toast('版本已删除', 'success');
    refreshCurrentView(true);
  } catch (error) {
    toast(error.message, 'error');
  }
}

/* ------------------------------------------------------------------ versions */
async function loadVersions(silent = false) {
  const token = state.routeToken;
  try {
    const data = await api('/api/versions/overview?limit=10');
    if (token !== state.routeToken || state.view !== 'versions') return;
    state.versionProjects = data.items || [];
    state.versionTotalProjects = data.total_projects || 0;
    renderVersionsPage(silent);
  } catch (error) {
    if (token === state.routeToken && !silent) renderError(error);
  }
}

function renderVersionsPage(silent = false) {
  if (!silent || !$('#versions-grid')) {
    const search = $('#versions-search')?.value || '';
    const statusFilter = $('#versions-status')?.value || 'all';
    setActions(`
      <button class="btn btn-ghost" data-action="refresh-view">${icon('refresh')}<span class="label">刷新</span></button>
      <button class="btn btn-primary" data-action="open-add-project">${icon('plus')}<span class="label">添加项目</span></button>
    `);
    $('#view-root').innerHTML = `
      <div class="toolbar versions-toolbar">
        <div class="toolbar-group">
          <label class="search-box">${icon('search')}<input id="versions-search" type="search" placeholder="搜索项目或版本标签…" value="${escapeHtml(search)}"></label>
          <select id="versions-status" class="select-sm">
            <option value="all">全部状态</option>
            <option value="done">已保存</option>
            <option value="downloading">下载中</option>
            <option value="available">待下载</option>
            <option value="ignored">历史版本</option>
            <option value="failed">失败</option>
            <option value="cancelled">已取消</option>
            <option value="empty">无附件</option>
          </select>
        </div>
        <span class="muted" id="versions-count" style="font-size:12px"></span>
      </div>
      <div class="versions-layout">
        <aside class="versions-nav" id="versions-nav" aria-label="项目筛选"></aside>
        <div class="versions-content">
          <div class="versions-grid" id="versions-grid"></div>
        </div>
      </div>`;
    if ($('#versions-status')) $('#versions-status').value = statusFilter;
  }
  renderVersionNav();
  renderVersionSections();
}

function versionNavContent() {
  const allCount = state.versionProjects.reduce(
    (total, item) => total + Number(item.total_releases || 0), 0
  );
  return `
    <div class="versions-nav-head"><span>项目</span><span class="badge badge-muted">${state.versionTotalProjects}</span></div>
    <button type="button" class="versions-nav-item ${state.versionFilter === 'all' ? 'active' : ''}" data-action="versions-filter" data-filter="all">
      <span class="nav-dot all">${icon('versions', 'icon-sm')}</span>
      <span class="versions-nav-name">全部项目</span>
      <span class="versions-nav-count">${allCount}</span>
    </button>
    ${state.versionProjects.map((item) => {
      const project = item.project;
      const statusClass = project.status === 'error' ? 'danger' : project.status === 'paused' ? 'warn' : 'success';
      return `<button type="button" class="versions-nav-item ${Number(state.versionFilter) === Number(project.id) ? 'active' : ''}" data-action="versions-filter" data-filter="${project.id}">
        <span class="nav-dot ${statusClass}"></span>
        <span class="versions-nav-name">${escapeHtml(project.display_name)}</span>
        <span class="versions-nav-count">${item.total_releases}</span>
      </button>`;
    }).join('')}
    <p class="versions-nav-note">左侧项目栏固定显示。每个项目默认 4 个版本，列表内滚动最多查看最近 10 个。</p>`;
}

function renderVersionNav() {
  const nav = $('#versions-nav');
  if (!nav) return;
  if (state.versionFilter !== 'all' && !state.versionProjects.some((item) => Number(item.project.id) === Number(state.versionFilter))) {
    state.versionFilter = 'all';
  }
  nav.innerHTML = versionNavContent();
}

function renderVersionSections() {
  const grid = $('#versions-grid');
  if (!grid) return;
  const status = $('#versions-status')?.value || 'all';
  const query = ($('#versions-search')?.value || '').trim().toLowerCase();
  let selected = state.versionFilter;
  if (selected !== 'all' && !state.versionProjects.some((item) => Number(item.project.id) === Number(selected))) {
    selected = 'all';
    state.versionFilter = 'all';
  }
  const sections = [];
  state.versionProjects.forEach((item) => {
    const project = item.project;
    if (selected !== 'all' && Number(project.id) !== Number(selected)) return;
    const projectHaystack = [
      project.display_name, project.full_name, project.owner, project.repo, project.latest_tag,
    ].join(' ').toLowerCase();
    const projectMatchesSearch = !query || projectHaystack.includes(query);
    let releases = item.releases || [];
    if (status !== 'all') {
      releases = releases.filter((release) => release.status === status);
    }
    if (!projectMatchesSearch) {
      releases = releases.filter((release) => {
        return [release.tag, release.name, release.revision]
          .join(' ').toLowerCase().includes(query);
      });
    }
    if ((query || status !== 'all') && !releases.length) return;
    sections.push(versionProjectCard(item, releases));
  });

  grid.classList.toggle(
    'single',
    selected !== 'all' || state.versionProjects.length === 1
  );
  if (!state.versionProjects.length) {
    grid.innerHTML = emptyState({
      iconName: 'versions',
      title: '版本库还是空的',
      text: '添加并检查项目后，每个项目最近的 Release 会分区显示在这里。',
      action: `<button class="btn btn-primary" data-action="open-add-project">${icon('plus')}添加项目</button>`,
    });
  } else if (!sections.length) {
    grid.innerHTML = emptyState({
      iconName: 'search',
      title: '没有匹配的版本',
      text: '调整左侧项目、状态筛选或搜索关键词。',
    });
  } else {
    grid.innerHTML = sections.join('');
  }
  $('#versions-count').textContent = `${state.versionTotalProjects} 个项目 · 每项默认 4 个 / 最多 10 个 · 列表滚动查看`;
}

function versionProjectCard(item, releases) {
  const project = item.project;
  const initial = (project.display_name || project.repo || '?').slice(0, 1).toUpperCase();
  const active = project.active || {};
  const busy = project.status === 'busy';
  return `<section class="version-project" id="version-project-${project.id}">
    <div class="version-project-head">
      <div class="project-avatar">${escapeHtml(initial)}</div>
      <div class="version-project-ident">
        <h3>${escapeHtml(project.display_name)}</h3>
        <a href="${escapeHtml(project.url)}" target="_blank" rel="noopener noreferrer">${icon('github')}${escapeHtml(project.full_name)}</a>
      </div>
      <div class="version-project-actions">
        <button class="icon-btn" data-action="check-project" data-id="${project.id}" title="立即检查" aria-label="立即检查" ${busy ? 'disabled' : ''}>${icon('refresh')}</button>
        <button class="btn btn-sm btn-ghost" data-action="open-project" data-id="${project.id}">全部 ${item.total_releases}</button>
      </div>
    </div>
    <div class="version-project-meta">
      <span data-project-badge="${project.id}">${projectStatusBadge(project)}</span>
      <span>${icon('archive', 'icon-sm')} ${project.version_count} 个已保存 · ${fmtBytes(project.storage_bytes)}</span>
    </div>
    <div data-project-progress="${project.id}">${busy ? progressHtml(active) : ''}</div>
    <div class="version-list" title="列表内滚动，最多显示最近 10 个版本">
      ${releases.length ? releases.map(versionItem).join('') : '<div class="version-empty">该筛选条件下没有版本</div>'}
    </div>
    <div class="version-project-foot">
      <span>${releases.length} / ${item.total_releases} 个 · 可滚动</span>
      <button class="link-button" data-action="open-project" data-id="${project.id}">查看全部 ${icon('arrow-right', 'icon-sm')}</button>
    </div>
  </section>`;
}

function versionItem(release) {
  const statusMeta = RELEASE_STATUS[release.status] || [release.status, 'muted'];
  const status = release.status;
  const isDownloading = status === 'downloading';
  let action = '';
  if (release.has_update) {
    action = `<button class="btn btn-xs btn-warning" data-action="download-release" data-id="${release.id}" title="附件有更新，重新下载">${icon('refresh')}更新</button>`;
  } else if (status === 'done' && release.archive_available) {
    action = `<a class="btn btn-xs btn-success" href="${escapeHtml(release.download_url)}" title="下载归档">${icon('download')}下载</a>`;
  } else if (['available', 'ignored', 'failed', 'cancelled'].includes(status)) {
    action = `<button class="btn btn-xs" data-action="download-release" data-id="${release.id}" title="下载此版本">${icon('download')}${status === 'ignored' ? '获取' : '下载'}</button>`;
  }
  const size = release.archive_size || release.total_size;
  return `<article class="version-item ${isDownloading ? 'is-downloading' : ''}">
    <div class="version-item-main">
      <div class="version-title-line">
        ${release.is_current ? '<span class="version-current-dot" title="当前版本"></span>' : ''}
        <button type="button" class="version-tag" data-action="release-detail" data-id="${release.id}" title="${escapeHtml(release.name || release.tag)}">${escapeHtml(release.tag)}</button>
        ${release.pinned ? `<span class="version-pin" title="固定版本">${icon('pin')}</span>` : ''}
        ${release.has_update ? `<span class="version-warning-icon" title="附件有更新">${icon('alert')}</span>` : ''}
      </div>
      <div class="version-meta-line">
        ${release.is_current ? '<span class="version-current-text">当前</span>' : ''}
        ${release.pinned ? '<span>固定</span>' : ''}
        ${release.prerelease ? '<span>预发布</span>' : ''}
        <span>${fmtDate(release.published_at || release.discovered_at, false)}</span>
        <span>${size ? fmtBytes(size) : '—'}</span>
        ${release.asset_count ? `<span>${release.asset_count} 个文件</span>` : ''}
      </div>
      ${release.status === 'failed' && release.error ? `<div class="version-error" title="${escapeHtml(release.error)}">${escapeHtml(release.error)}</div>` : ''}
    </div>
    <div class="version-item-side">
      <span class="badge badge-${statusMeta[1]}" data-release-status="${release.id}"><span class="badge-dot"></span>${escapeHtml(statusMeta[0])}</span>
      ${action}
      ${status !== 'downloading' ? `<button class="icon-btn ${release.pinned ? 'active' : ''}" data-action="pin-release" data-id="${release.id}" title="${release.pinned ? '取消固定' : '固定版本'}" aria-label="${release.pinned ? '取消固定' : '固定版本'}" style="${release.pinned ? 'color:var(--warning)' : ''}">${icon('pin')}</button>` : ''}
      <button class="icon-btn" data-action="release-detail" data-id="${release.id}" title="版本详情" aria-label="版本详情">${icon('info')}</button>
    </div>
  </article>`;
}

/* ------------------------------------------------------------------ settings */
async function loadSettings() {
  const token = state.routeToken;
  try {
    const [settingsData, systemData] = await Promise.all([
      api('/api/settings'),
      api('/api/system'),
    ]);
    if (token !== state.routeToken || state.view !== 'settings') return;
    state.settings = settingsData.settings;
    state.system = systemData;
    updateGlobalStatus(systemData.system);
    renderSettingsPage();
  } catch (error) {
    if (token === state.routeToken) renderError(error);
  }
}

function renderSettingsPage() {
  const settings = state.settings;
  const system = state.system;
  const disk = system?.disk || {};
  const stats = system?.stats || {};
  const scheduler = system?.system?.scheduler || {};
  const rate = scheduler.rate_limit || {};
  setActions(`
    <button class="btn btn-ghost" data-action="refresh-view">${icon('refresh')}<span class="label">刷新</span></button>
    <button class="btn btn-primary" data-action="save-settings">${icon('check-circle')}<span class="label">保存设置</span></button>
  `);
  const storagePercent = disk.total ? Math.round((disk.used / disk.total) * 100) : 0;
  $('#view-root').innerHTML = `
    <div id="settings-form" class="settings-layout">
      <div class="settings-main">
        <section class="panel settings-card">
          <div class="settings-card-head">
            <div class="settings-icon">${icon('github')}</div>
            <div><h3>GitHub 接入</h3><p>配置全局 Token 可访问私有仓库，并将 API 限额从 60 次/小时提升到 5000 次/小时。</p></div>
          </div>
          <div class="form-grid">
            <label class="field span-2">
              <span class="field-label">Personal Access Token <small>${settings.github_token_set ? `已设置 ${escapeHtml(settings.github_token_hint)}` : '未设置'}</small></span>
              <span class="input-wrap">${icon('key', 'input-icon')}<input id="settings-token" class="input" type="password" placeholder="${settings.github_token_set ? '留空保持不变' : 'ghp_… 或 github_pat_…'}" autocomplete="new-password"></span>
            </label>
            ${settings.github_token_set ? `<label class="inline span-2" style="font-size:12px;color:var(--muted)"><input type="checkbox" id="settings-clear-token"> 清除全局 GitHub Token</label>` : ''}
            <div class="span-2 actions">
              <button type="button" class="btn" data-action="test-connection">${icon('zap')}测试 GitHub 连接</button>
              <span class="form-note">Token 仅保存在本地 SQLite，不会输出到日志或前端。</span>
            </div>
            <div class="span-2" id="connection-test-result" hidden></div>
          </div>
        </section>

        <section class="panel settings-card">
          <div class="settings-card-head">
            <div class="settings-icon cyan">${icon('globe')}</div>
            <div><h3>网络代理</h3><p>支持 HTTP CONNECT、SOCKS5 与 SOCKS4，用于访问 GitHub API 和下载 Release 文件。</p></div>
          </div>
          <div class="switch-row" style="padding-top:0">
            <div class="switch-copy"><strong>启用代理</strong><span>API 请求与资源下载都会经过代理</span></div>
            <label class="switch"><input type="checkbox" id="settings-proxy-enabled" ${settings.proxy_enabled ? 'checked' : ''}><span></span></label>
          </div>
          <div class="form-grid">
            <label class="field span-2">
              <span class="field-label">代理地址 <small>http:// / socks5:// / socks5h://</small></span>
              <input id="settings-proxy-url" class="input" placeholder="http://192.168.1.10:7890 或 socks5h://127.0.0.1:1080" value="${escapeHtml(settings.proxy_url || '')}" autocomplete="off">
              <span class="form-note">在 Docker 容器内不要使用 <code>127.0.0.1</code> 指向宿主机代理；请填写宿主机局域网 IP 或 <code>host.docker.internal</code>（Linux 可加 host-gateway）。</span>
            </label>
            <label class="field">
              <span class="field-label">代理用户名 <small>可选</small></span>
              <input id="settings-proxy-user" class="input" value="${escapeHtml(settings.proxy_username || '')}" autocomplete="off">
            </label>
            <label class="field">
              <span class="field-label">代理密码 <small>${settings.proxy_password_set ? `已设置 ${escapeHtml(settings.proxy_password_hint)}` : '可选'}</small></span>
              <input id="settings-proxy-pass" class="input" type="password" placeholder="${settings.proxy_password_set ? '留空保持不变' : '可选'}" autocomplete="new-password">
              ${settings.proxy_password_set ? `<label class="inline" style="font-size:11.5px;color:var(--muted)"><input type="checkbox" id="settings-clear-proxy-pass"> 清除代理密码</label>` : ''}
            </label>
            <div class="span-2 actions">
              <button type="button" class="btn" data-action="test-connection">${icon('activity')}测试代理与 GitHub</button>
              <span class="form-note">建议先保存设置，再执行测试。</span>
            </div>
            <div class="span-2" id="proxy-test-result" hidden></div>
          </div>
        </section>

        <section class="panel settings-card">
          <div class="settings-card-head">
            <div class="settings-icon green">${icon('archive')}</div>
            <div><h3>下载与归档默认值</h3><p>仅影响之后新添加的项目，已有项目保持自身配置。</p></div>
          </div>
          <div class="form-grid">
            <label class="field">
              <span class="field-label">默认检查间隔 <small>秒</small></span>
              <input id="settings-interval" class="input" type="number" min="60" max="604800" value="${settings.default_check_interval}">
            </label>
            <label class="field">
              <span class="field-label">默认保留版本数 <small>0 = 不限制</small></span>
              <input id="settings-keep" class="input" type="number" min="0" max="100" value="${settings.default_keep_versions}">
            </label>
            <div class="field">
              <span class="field-label">默认归档格式</span>
              <div class="segmented">
                <label><input type="radio" name="settings-format" value="zip" ${settings.default_archive_format === 'zip' ? 'checked' : ''}><span>ZIP</span></label>
                <label><input type="radio" name="settings-format" value="tar.gz" ${settings.default_archive_format === 'tar.gz' ? 'checked' : ''}><span>TAR.GZ</span></label>
              </div>
            </div>
            <label class="field">
              <span class="field-label">请求超时 <small>秒</small></span>
              <input id="settings-timeout" class="input" type="number" min="10" max="600" value="${settings.request_timeout}">
            </label>
            <div class="field span-2">
              <span class="field-label">压缩等级 <small>0 = 仅打包，9 = 最高压缩</small></span>
              <div class="range-row"><input id="settings-compression" type="range" min="0" max="9" step="1" value="${settings.compression_level}"><span class="range-value" id="compression-value">${settings.compression_level}</span></div>
              <span class="form-note">Release 资源通常已被压缩，高等级会消耗更多 ARM CPU 时间。0 或 1 可显著加快归档速度。</span>
            </div>
            <label class="field">
              <span class="field-label">并发下载数 <small>重启后生效</small></span>
              <input id="settings-parallel" class="input" type="number" min="1" max="4" value="${settings.max_parallel_downloads}">
            </label>
            <label class="field">
              <span class="field-label">日志保留条数</span>
              <input id="settings-log-limit" class="input" type="number" min="100" max="5000" value="${settings.log_limit}">
            </label>
            <div class="switch-row">
              <div class="switch-copy"><strong>自动下载</strong><span>新项目默认自动下载</span></div>
              <label class="switch"><input type="checkbox" id="settings-auto" ${settings.default_auto_download ? 'checked' : ''}><span></span></label>
            </div>
            <div class="switch-row">
              <div class="switch-copy"><strong>包含预发布</strong><span>新项目默认监控 prerelease</span></div>
              <label class="switch"><input type="checkbox" id="settings-prerelease" ${settings.default_include_prerelease ? 'checked' : ''}><span></span></label>
            </div>
          </div>
        </section>

        <section class="panel settings-card danger-zone">
          <div class="settings-card-head">
            <div class="settings-icon red">${icon('shield')}</div>
            <div><h3>访问控制</h3><p>管理员用户名和密码用于登录。仅在完全可信的局域网中可以关闭。</p></div>
          </div>
          <label class="field" style="margin-bottom:14px">
            <span class="field-label">管理员用户名 <small>登录用，默认 admin</small></span>
            <span class="input-wrap">${icon('user', 'input-icon')}<input id="settings-username" class="input" value="${escapeHtml(settings.username || 'admin')}" maxlength="64" autocomplete="username"></span>
          </label>
          <div class="switch-row" style="padding-top:0">
            <div class="switch-copy"><strong>关闭密码登录</strong><span>任何能访问端口的人都可以查看和修改所有配置</span></div>
            <label class="switch"><input type="checkbox" id="settings-auth-disabled" ${settings.auth_disabled ? 'checked' : ''}><span></span></label>
          </div>
          ${settings.auth_disabled ? '<div class="note warning">访问控制当前已关闭。建议重新启用并设置强密码。</div>' : ''}
          ${settings.password_is_default ? '<div class="note warning" style="margin-top:10px">仍在使用初始密码，请在下方的密码表单中修改。</div>' : ''}
          <div class="actions" style="margin-top:12px">
            <button type="button" class="btn btn-ghost" data-action="logout">${icon('logout')}退出登录</button>
            <button type="button" class="btn btn-ghost" data-action="toggle-theme">${icon('sun')}切换主题</button>
          </div>
        </section>

        <div class="settings-actions">
          <button type="button" class="btn btn-primary" data-action="save-settings">${icon('check-circle')}保存全部设置</button>
        </div>
      </div>

      <aside class="settings-side">
        <section class="panel settings-card">
          <div class="settings-card-head">
            <div class="settings-icon cyan">${icon('hard-drive')}</div>
            <div><h3>存储与运行状态</h3><p>数据目录挂载在容器 <code>/data</code></p></div>
          </div>
          <div class="storage-bar"><span style="width:${storagePercent}%"></span></div>
          <div class="storage-meta"><span>${fmtBytes(disk.used)} / ${fmtBytes(disk.total)}</span><span>${storagePercent}%</span></div>
          <div class="kv-list" style="margin-top:16px">
            <div class="kv"><span>归档数据</span><strong>${fmtBytes(disk.data_bytes)}</strong></div>
            <div class="kv"><span>剩余空间</span><strong>${fmtBytes(disk.free)}</strong></div>
            <div class="kv"><span>项目 / 版本</span><strong>${stats.projects || 0} / ${stats.versions || 0}</strong></div>
            <div class="kv"><span>数据目录</span><strong class="mono">${escapeHtml(system?.system?.data_dir || '—')}</strong></div>
            <div class="kv"><span>版本</span><strong>v${escapeHtml(system?.system?.version || '1.3.1')}</strong></div>
            <div class="kv"><span>运行环境</span><strong>Python ${escapeHtml(system?.system?.python || '—')}</strong></div>
            <div class="kv"><span>运行时长</span><strong>${fmtDuration(system?.system?.uptime || 0)}</strong></div>
            <div class="kv"><span>GitHub API</span><strong>${rate.remaining != null ? `剩余 ${rate.remaining} / ${rate.limit}` : '等待请求'}</strong></div>
          </div>
        </section>

        <section class="panel settings-card">
          <div class="settings-card-head">
            <div class="settings-icon green">${icon('lock')}</div>
            <div><h3>修改密码</h3><p>修改后所有旧的登录会话会立即失效。</p></div>
          </div>
          <form id="password-form" class="form-section" novalidate>
            <div id="password-error" class="form-error" hidden></div>
            <label class="field"><span class="field-label">当前密码</span><input id="password-current" class="input" type="password" autocomplete="current-password" required></label>
            <label class="field"><span class="field-label">新密码 <small>至少 8 位</small></span><input id="password-new" class="input" type="password" autocomplete="new-password" minlength="8" required></label>
            <label class="field"><span class="field-label">确认新密码</span><input id="password-confirm" class="input" type="password" autocomplete="new-password" minlength="8" required></label>
            <button type="submit" class="btn btn-block">${icon('key')}更新密码</button>
          </form>
        </section>

        <section class="panel settings-card">
          <div class="settings-card-head">
            <div class="settings-icon">${icon('info')}</div>
            <div><h3>部署提示</h3><p>备份 <code>/data</code> 即可保存全部配置与归档。</p></div>
          </div>
          <div class="note">
            <strong>反向代理：</strong>若通过 HTTPS 域名访问，请将容器端口 <code>8080</code> 反代，并考虑设置 <code>COOKIE_SECURE=1</code>。<br><br>
            <strong>代理地址：</strong>容器内的 <code>127.0.0.1</code> 是容器自身。访问宿主机代理请使用网桥地址或 <code>host.docker.internal</code>。<br><br>
            <strong>版本保留：</strong>当前版本与固定版本不会被自动清理；手动删除固定版本前需先取消固定。
          </div>
        </section>
      </aside>
    </div>`;
  const range = $('#settings-compression');
  if (range) {
    range.addEventListener('input', () => {
      $('#compression-value').textContent = range.value;
    });
  }
}

function collectProxyDraft() {
  return {
    proxy_enabled: $('#settings-proxy-enabled')?.checked || false,
    proxy_url: $('#settings-proxy-url')?.value.trim() || '',
    proxy_username: $('#settings-proxy-user')?.value.trim() || '',
    proxy_password: $('#settings-proxy-pass')?.value || '',
    clear_proxy_password: $('#settings-clear-proxy-pass')?.checked || false,
  };
}

async function testConnection(button) {
  const resultIds = ['connection-test-result', 'proxy-test-result'];
  const token = $('#settings-token')?.value.trim();
  const draft = collectProxyDraft();
  const payload = {
    proxy_enabled: draft.proxy_enabled,
    proxy_url: draft.proxy_url,
    proxy_username: draft.proxy_username,
    ...(draft.proxy_password ? { proxy_password: draft.proxy_password } : {}),
    ...(draft.clear_proxy_password ? { clear_proxy_password: true } : {}),
    ...(token ? { github_token: token } : {}),
    ...($('#settings-clear-token')?.checked ? { clear_github_token: true } : {}),
  };
  const original = button.innerHTML;
  button.disabled = true;
  button.innerHTML = `${icon('refresh')}测试中…`;
  resultIds.forEach((id) => {
    const box = $(`#${id}`);
    if (box) {
      box.hidden = false;
      box.className = 'test-result';
      box.textContent = '正在连接 GitHub…';
    }
  });
  try {
    const data = await api('/api/settings/test', { method: 'POST', body: payload });
    resultIds.forEach((id) => {
      const box = $(`#${id}`);
      if (!box) return;
      box.hidden = false;
      box.className = `test-result ${data.ok ? 'ok' : 'fail'}`;
      box.textContent = `${data.message}${data.latency_ms != null ? `（${data.latency_ms} ms）` : ''}`;
    });
    toast(data.ok ? 'GitHub 连接正常' : data.message, data.ok ? 'success' : 'error');
  } catch (error) {
    resultIds.forEach((id) => {
      const box = $(`#${id}`);
      if (box) {
        box.hidden = false;
        box.className = 'test-result fail';
        box.textContent = error.message;
      }
    });
    toast(error.message, 'error');
  } finally {
    button.disabled = false;
    button.innerHTML = original;
  }
}

async function saveSettings(form) {
  const errorBox = $('#password-error');
  if (errorBox) errorBox.hidden = true;
  let disableAuth = $('#settings-auth-disabled')?.checked || false;
  if (disableAuth && !state.settings.auth_disabled) {
    const confirmed = await askConfirm({
      title: '关闭访问控制？',
      message: '关闭后，任何能访问此端口的人都可以查看归档、修改项目和设置，无需密码。请确认服务仅在可信网络中暴露。',
      confirmText: '仍然关闭',
      danger: true,
    });
    if (!confirmed) {
      $('#settings-auth-disabled').checked = false;
      disableAuth = false;
    }
  }
  const token = $('#settings-token')?.value.trim();
  const proxyPass = $('#settings-proxy-pass')?.value || '';
  const body = {
    username: $('#settings-username').value.trim(),
    proxy_enabled: $('#settings-proxy-enabled').checked,
    proxy_url: $('#settings-proxy-url').value.trim(),
    proxy_username: $('#settings-proxy-user').value.trim(),
    default_check_interval: Number($('#settings-interval').value || 3600),
    default_keep_versions: Number($('#settings-keep').value || 0),
    default_archive_format: $('input[name="settings-format"]:checked')?.value || 'zip',
    compression_level: Number($('#settings-compression').value || 6),
    request_timeout: Number($('#settings-timeout').value || 60),
    max_parallel_downloads: Number($('#settings-parallel').value || 2),
    log_limit: Number($('#settings-log-limit').value || 500),
    default_auto_download: $('#settings-auto').checked,
    default_include_prerelease: $('#settings-prerelease').checked,
    auth_disabled: disableAuth,
    confirm_insecure: disableAuth ? true : undefined,
  };
  if (token) body.github_token = token;
  if ($('#settings-clear-token')?.checked) body.clear_github_token = true;
  if (proxyPass) body.proxy_password = proxyPass;
  if ($('#settings-clear-proxy-pass')?.checked) body.clear_proxy_password = true;
  try {
    const button = $('[data-action="save-settings"]');
    if (button) button.disabled = true;
    const data = await api('/api/settings', { method: 'PUT', body });
    state.settings = data.settings;
    if (state.auth) {
      state.auth.auth_disabled = data.settings.auth_disabled;
      state.auth.password_is_default = data.settings.password_is_default;
      state.auth.username = data.settings.username;
    }
    toast('设置已保存', 'success');
    await loadSettings();
  } catch (error) {
    toast(error.message, 'error');
  } finally {
    const button = $('[data-action="save-settings"]');
    if (button) button.disabled = false;
  }
}

async function changePassword(form) {
  const errorBox = $('#password-error');
  errorBox.hidden = true;
  const current = $('#password-current').value;
  const next = $('#password-new').value;
  const confirm = $('#password-confirm').value;
  if (next.length < 8) {
    errorBox.textContent = '新密码至少需要 8 位';
    errorBox.hidden = false;
    return;
  }
  if (next !== confirm) {
    errorBox.textContent = '两次输入的新密码不一致';
    errorBox.hidden = false;
    return;
  }
  try {
    await api('/api/auth/password', {
      method: 'POST',
      body: { current_password: current, new_password: next },
    });
    if (state.auth) state.auth.password_is_default = false;
    form.reset();
    toast('密码已更新，旧会话已失效', 'success');
    await loadSettings();
  } catch (error) {
    errorBox.textContent = error.message;
    errorBox.hidden = false;
  }
}

/* ---------------------------------------------------------------------- logs */
async function loadLogs(silent = false) {
  const token = state.routeToken;
  try {
    const [logsData, projectsData] = await Promise.all([
      api('/api/logs?limit=300'),
      api('/api/projects'),
    ]);
    if (token !== state.routeToken || state.view !== 'logs') return;
    state.logs = logsData.items || [];
    state.projects = projectsData.items || [];
    renderLogsPage(silent);
  } catch (error) {
    if (token === state.routeToken && !silent) renderError(error);
  }
}

function renderLogsPage(silent = false) {
  const level = $('#logs-level')?.value || 'all';
  const project = $('#logs-project')?.value || 'all';
  if (!silent || !$('#logs-list')) {
    setActions(`
      <button class="btn btn-ghost" data-action="refresh-view">${icon('refresh')}<span class="label">刷新</span></button>
      <button class="btn btn-danger" data-action="clear-logs">${icon('trash')}<span class="label">清空</span></button>
    `);
    $('#view-root').innerHTML = `
      <div class="log-toolbar">
        <div class="toolbar-group">
          <select id="logs-level" class="select-sm">
            <option value="all">全部级别</option>
            <option value="info">信息</option>
            <option value="success">成功</option>
            <option value="warning">警告</option>
            <option value="error">错误</option>
            <option value="debug">调试</option>
          </select>
          <select id="logs-project" class="select-sm">
            <option value="all">全部项目</option>
            ${state.projects.map((item) => `<option value="${item.id}">${escapeHtml(item.display_name)}</option>`).join('')}
          </select>
          <label class="inline muted" style="font-size:11.5px"><input type="checkbox" id="logs-auto" checked> 自动刷新</label>
        </div>
        <span class="muted" id="logs-count" style="font-size:12px"></span>
      </div>
      <div id="logs-list"></div>`;
    $('#logs-level').value = level;
    $('#logs-project').value = project;
  }
  renderLogList();
}

function renderLogList() {
  const level = $('#logs-level')?.value || 'all';
  const project = $('#logs-project')?.value || 'all';
  const filtered = state.logs.filter((log) => {
    if (level !== 'all' && log.level !== level) return false;
    if (project !== 'all' && Number(log.project_id) !== Number(project)) return false;
    return true;
  });
  const container = $('#logs-list');
  if (!container) return;
  $('#logs-count').textContent = `${filtered.length} 条记录`;
  if (!filtered.length) {
    container.innerHTML = emptyState({ iconName: 'logs', title: '暂无日志', text: '检查、下载和设置操作都会记录在这里。' });
    return;
  }
  const labels = { info: '信息', success: '成功', warning: '警告', error: '错误', debug: '调试' };
  container.innerHTML = `<div class="log-list">${filtered.map((log) => `<div class="log-row">
    <div class="log-time">${fmtDate(log.ts)}</div>
    <div class="log-level ${escapeHtml(log.level)}">${labels[log.level] || escapeHtml(log.level)}</div>
    <div class="log-message">${log.project_name ? `<div class="log-project">${escapeHtml(log.project_name)}</div>` : ''}${escapeHtml(log.message)}</div>
  </div>`).join('')}</div>`;
}

async function clearLogs() {
  const confirmed = await askConfirm({
    title: '清空全部日志？',
    message: '日志记录会被永久删除，但不会影响项目、归档或设置。',
    confirmText: '清空日志',
    danger: true,
  });
  if (!confirmed) return;
  try {
    await api('/api/logs', { method: 'DELETE' });
    toast('日志已清空', 'success');
    await loadLogs();
  } catch (error) {
    toast(error.message, 'error');
  }
}

/* --------------------------------------------------------------------- modal */
function openModal({ eyebrow = '', title = '', subtitle = '', body = '', footer = '', size = '', onMount = null, onClose = null }) {
  closeModal();
  const root = $('#modal-root');
  root.innerHTML = `<div class="modal-backdrop" data-modal-backdrop>
    <div class="modal ${size ? `modal-${size}` : ''}" role="dialog" aria-modal="true" aria-label="${escapeHtml(title)}">
      <div class="modal-head">
        <div><span class="eyebrow">${escapeHtml(eyebrow)}</span><h2>${escapeHtml(title)}</h2>${subtitle ? `<p>${escapeHtml(subtitle)}</p>` : ''}</div>
        <button type="button" class="icon-btn modal-close" data-action="close-modal" aria-label="关闭">${icon('close')}</button>
      </div>
      <div class="modal-body">${body}</div>
      ${footer ? `<div class="modal-foot">${footer}</div>` : ''}
    </div>
  </div>`;
  state.modal = { type: 'generic' };
  document.body.style.overflow = 'hidden';
  const backdrop = root.firstElementChild;
  backdrop.addEventListener('click', (event) => {
    if (event.target === backdrop) closeModal();
  });
  if (typeof onMount === 'function') onMount(root);
  state.modal = { type: 'generic', onClose };
  setTimeout(() => {
    const focusable = root.querySelector('input:not([type="hidden"]):not([disabled]), textarea, select, button.btn-primary');
    focusable?.focus();
  }, 60);
}

function closeModal() {
  const root = $('#modal-root');
  const onClose = state.modal?.onClose;
  if (state.modal?.resolve) {
    state.modal.resolve(false);
  }
  root.innerHTML = '';
  document.body.style.overflow = '';
  state.modal = null;
  if (typeof onClose === 'function') onClose();
}

function askConfirm({ title, message, confirmText = '确认', danger = false }) {
  return new Promise((resolve) => {
    openModal({
      eyebrow: 'CONFIRM',
      title,
      size: 'sm',
      body: `<div class="confirm-copy">${escapeHtml(message)}</div>`,
      footer: `<button type="button" class="btn btn-ghost" data-action="confirm-no">取消</button><div class="modal-foot-right"><button type="button" class="btn ${danger ? 'btn-danger' : 'btn-primary'}" data-action="confirm-yes">${escapeHtml(confirmText)}</button></div>`,
      onClose: () => resolve(false),
    });
    state.modal = {
      ...(state.modal || {}),
      resolve,
      confirmYes: () => {
        resolve(true);
        state.modal = null;
        $('#modal-root').innerHTML = '';
        document.body.style.overflow = '';
      },
      onClose: () => resolve(false),
    };
  });
}

/* -------------------------------------------------------------------- toasts */
function toast(message, type = 'info', timeout = 4200) {
  const root = $('#toast-root');
  const icons = { success: 'check-circle', error: 'alert', warning: 'alert', info: 'info' };
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  el.innerHTML = `${icon(icons[type] || 'info')}<div>${escapeHtml(message)}</div>`;
  root.appendChild(el);
  while (root.children.length > 4) root.removeChild(root.firstElementChild);
  setTimeout(() => {
    el.style.opacity = '0';
    el.style.transform = 'translateY(6px)';
    setTimeout(() => el.remove(), 200);
  }, timeout);
}

/* ------------------------------------------------------------------- actions */
async function handleAction(action, element) {
  switch (action) {
    case 'toggle-theme':
      toggleTheme();
      break;
    case 'logout':
      if (state.auth?.auth_disabled) {
        location.reload();
        break;
      }
      try {
        await api('/api/auth/logout', { method: 'POST', body: {} });
      } catch (error) {
        // ignore network errors; the cookie will expire eventually
      }
      state.auth.authenticated = false;
      showLogin();
      break;
    case 'refresh-view':
      refreshCurrentView();
      break;
    case 'retry':
      refreshCurrentView();
      break;
    case 'open-add-project':
      openProjectModal();
      break;
    case 'versions-filter':
      state.versionFilter = element.dataset.filter || 'all';
      renderVersionNav();
      renderVersionSections();
      if (window.innerWidth < 900) {
        $('.versions-content')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
      break;
    case 'open-edit-project':
      openEditProject(Number(element.dataset.id));
      break;
    case 'open-project':
      openProjectDetail(Number(element.dataset.id));
      break;
    case 'check-project':
      await checkProject(Number(element.dataset.id));
      break;
    case 'toggle-project':
      await toggleProject(Number(element.dataset.id));
      break;
    case 'check-all':
      await checkAllProjects();
      break;
    case 'delete-project':
      await deleteProject(Number(element.dataset.id));
      break;
    case 'download-release':
      await downloadRelease(Number(element.dataset.id));
      break;
    case 'pause-download':
      await pauseDownload(Number(element.dataset.id));
      break;
    case 'resume-download':
      await resumeDownload(Number(element.dataset.id));
      break;
    case 'cancel-download':
      await cancelDownload(Number(element.dataset.id));
      break;
    case 'pin-release':
      await pinRelease(Number(element.dataset.id));
      break;
    case 'activate-release':
      await activateRelease(Number(element.dataset.id));
      break;
    case 'delete-release':
      await deleteRelease(Number(element.dataset.id));
      break;
    case 'release-detail':
      await openReleaseDetail(Number(element.dataset.id));
      break;
    case 'set-interval': {
      const input = $('#project-interval');
      if (input) input.value = element.dataset.seconds;
      break;
    }
    case 'copy-text':
      await copyText(element.dataset.copy || '');
      break;
    case 'modal-refresh': {
      const id = Number(element.dataset.id);
      element.disabled = true;
      try {
        await refreshProjectDetail(id);
      } catch (error) {
        toast(error.message, 'error');
      } finally {
        element.disabled = false;
      }
      break;
    }
    case 'test-connection':
      await testConnection(element);
      break;
    case 'save-settings':
      await saveSettings();
      break;
    case 'clear-logs':
      await clearLogs();
      break;
    case 'close-modal':
      closeModal();
      break;
    case 'confirm-yes':
      state.modal?.confirmYes?.();
      break;
    case 'confirm-no':
      closeModal();
      break;
    default:
      break;
  }
}

async function openEditProject(id) {
  try {
    const { project } = await api(`/api/projects/${encodeURIComponent(id)}`);
    openProjectModal(project);
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function checkProject(id) {
  try {
    await api(`/api/projects/${encodeURIComponent(id)}/check`, { method: 'POST', body: {} });
    toast('检查任务已加入队列', 'success');
    setTimeout(() => refreshCurrentView(true), 700);
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function toggleProject(id) {
  const project = state.projects.find((item) => Number(item.id) === Number(id));
  if (!project) return;
  const action = project.enabled ? 'pause' : 'resume';
  try {
    await api(`/api/projects/${encodeURIComponent(id)}/${action}`, { method: 'POST', body: {} });
    toast(project.enabled ? '已暂停自动检查' : '已恢复自动检查', 'success');
    refreshCurrentView(true);
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function checkAllProjects() {
  let projects = state.projects;
  try {
    const data = await api('/api/projects');
    projects = data.items || [];
  } catch (error) {
    toast(error.message, 'error');
    return;
  }
  const enabled = projects.filter((project) => project.enabled && project.status !== 'busy');
  if (!enabled.length) {
    toast('没有可检查的项目', 'warning');
    return;
  }
  const results = await Promise.allSettled(
    enabled.map((project) => api(`/api/projects/${encodeURIComponent(project.id)}/check`, { method: 'POST', body: {} })),
  );
  const ok = results.filter((result) => result.status === 'fulfilled').length;
  toast(`已排队 ${ok} 个检查任务`, ok ? 'success' : 'error');
  setTimeout(() => refreshCurrentView(true), 800);
}

async function copyText(text) {
  try {
    if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(text);
    else {
      const area = document.createElement('textarea');
      area.value = text;
      document.body.appendChild(area);
      area.select();
      document.execCommand('copy');
      area.remove();
    }
    toast('已复制到剪贴板', 'success', 1800);
  } catch (error) {
    toast('复制失败，请手动选择文本', 'error');
  }
}

/* -------------------------------------------------------------------- theme */
function applyStoredTheme() {
  let theme = 'dark';
  try {
    theme = localStorage.getItem('releasehub-theme') || 'dark';
  } catch (error) {
    theme = 'dark';
  }
  applyTheme(theme);
}

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme === 'light' ? 'light' : 'dark';
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute('content', theme === 'light' ? '#f3f6fc' : '#080d1a');
  $$('[data-action="toggle-theme"] use').forEach((use) => {
    use.setAttribute('href', theme === 'light' ? '#i-moon' : '#i-sun');
  });
}

function toggleTheme() {
  const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
  applyTheme(next);
  try {
    localStorage.setItem('releasehub-theme', next);
  } catch (error) {
    // ignore quota/private mode failures
  }
}

/* -------------------------------------------------------------------- events */
function bindEvents() {
  document.addEventListener('click', (event) => {
    const route = event.target.closest('[data-route]');
    if (route) {
      event.preventDefault();
      navigate(route.dataset.route);
      return;
    }
    const actionElement = event.target.closest('[data-action]');
    if (actionElement) {
      if (actionElement.disabled) return;
      event.preventDefault();
      handleAction(actionElement.dataset.action, actionElement).catch((error) => {
        console.error(error);
        toast(error.message || '操作失败', 'error');
      });
    }
  });

  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && $('.modal-backdrop')) {
      closeModal();
    }
  });

  document.addEventListener('input', (event) => {
    if (event.target.id === 'project-search') renderProjectGrid();
    if (event.target.id === 'versions-search') renderVersionSections();
    if (event.target.id === 'logs-level' || event.target.id === 'logs-project') renderLogList();
    if (event.target.id === 'settings-compression') {
      const value = $('#compression-value');
      if (value) value.textContent = event.target.value;
    }
  });

  document.addEventListener('change', (event) => {
    if (event.target.id === 'project-status') renderProjectGrid();
    if (event.target.id === 'versions-status') renderVersionSections();
    if (event.target.id === 'logs-level' || event.target.id === 'logs-project') renderLogList();
  });

  document.addEventListener('submit', (event) => {
    const form = event.target;
    if (form.id === 'login-form') {
      event.preventDefault();
      submitLogin();
    } else if (form.id === 'project-form') {
      event.preventDefault();
      saveProject(form);
    } else if (form.id === 'settings-form') {
      event.preventDefault();
      saveSettings(form);
    } else if (form.id === 'password-form') {
      event.preventDefault();
      changePassword(form);
    }
  });

  $('#login-eye')?.addEventListener('click', () => {
    const input = $('#login-password');
    const use = $('#login-eye use');
    if (!input) return;
    const showing = input.type === 'text';
    input.type = showing ? 'password' : 'text';
    if (use) use.setAttribute('href', showing ? '#i-eye' : '#i-eye-off');
  });

  window.addEventListener('hashchange', () => {
    const view = location.hash.replace(/^#\/?/, '').split('?')[0] || 'dashboard';
    if (PAGE_META[view] && view !== state.view) navigate(view, { updateHash: false });
  });

  window.addEventListener('beforeunload', () => {
    if (pollTimer) clearInterval(pollTimer);
  });
}

async function submitLogin() {
  const input = $('#login-password');
  const usernameInput = $('#login-username');
  const button = $('#login-submit');
  const errorBox = $('#login-error');
  const password = input.value;
  const username = (usernameInput?.value || '').trim();
  errorBox.hidden = true;
  if (!username) {
    errorBox.textContent = '请输入管理员用户名';
    errorBox.hidden = false;
    usernameInput?.focus();
    return;
  }
  if (!password) {
    errorBox.textContent = '请输入管理员密码';
    errorBox.hidden = false;
    return;
  }
  button.disabled = true;
  button.querySelector('span').textContent = '登录中…';
  try {
    await api('/api/auth/login', { method: 'POST', body: { username, password }, noAuthRedirect: true });
    const status = await api('/api/auth/status', { noAuthRedirect: true });
    state.auth = status;
    input.value = '';
    startApp();
  } catch (error) {
    errorBox.textContent = error.message;
    errorBox.hidden = false;
    input.select();
  } finally {
    button.disabled = false;
    button.querySelector('span').textContent = '进入控制台';
  }
}

/* ---------------------------------------------------------------------- init */
bootstrap();
