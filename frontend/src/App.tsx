import {
  Activity,
  FlaskConical,
  Settings,
  ListTree,
  BriefcaseBusiness,
} from "lucide-react";
import { lazy, Suspense, useEffect, useState } from "react";
import { readPage, visibleRoute, type Page } from './navigation';
import Login from './pages/Login';
import type { User } from './pages/Users';
import { apiGet, apiPost, setAuthToken } from './api';

const Research = lazy(() => import('./pages/Research'));
const StudyReplay = lazy(() => import('./pages/StudyReplay'));
const StockAnalysis = lazy(() => import('./pages/StockAnalysis'));
const DataHealth = lazy(() => import('./pages/DataHealth'));
const Users = lazy(() => import('./pages/Users'));

const navItems = [
  { key: 'research', label: '研究中心', icon: FlaskConical, intro: '跟踪研究课题、Agent 工作摘要与版本决策' },
  { key: 'timing', label: '单股择时', icon: ListTree, intro: '查阅建仓、加减仓、清仓与逐股回放' },
  { key: 'portfolio', label: '组合持仓', icon: BriefcaseBusiness, intro: '检查模拟持仓、调仓计划、收益与回撤' },
  { key: 'system', label: '系统管理', icon: Settings, intro: '同步市场行情、检查数据完整性和管理后台任务' },
] as const;

const sections: Partial<Record<Page, [string, string, ReturnType<typeof readPage>['section']?][]>> = {
  timing: [['timing', '策略训练回放'], ['stockPool', '股票池与每日信号', 'stocks']],
  system: [['system', '数据中心'], ['system/users', '用户管理', 'users']],
};

const sectionIntro = {
  stocks: '管理自选，查看默认模拟策略的收盘信号和历史买卖点',
  users: '管理平台用户与登录权限',
};

export function WorkspaceNav({ active }: { active: Page }) {
  return <nav className="nav-list" aria-label="管理台导航">
    {navItems.map(({ key, icon: Icon, label }) =>
      <button key={key} type="button" className={active === key ? 'nav-item active' : 'nav-item'}
        aria-current={active === key ? 'page' : undefined} onClick={() => { window.location.hash = '/' + key; }}>
        <Icon size={17} /><span>{label}</span>
      </button>)}
  </nav>;
}

export function SectionNav({ page, section, admin }: ReturnType<typeof readPage> & { admin: boolean }) {
  const tabs = sections[page]?.filter(([, , target]) => target !== 'users' || admin);
  if (!tabs) return null;
  return <nav className="workspace-tabs" aria-label={navItems.find(item => item.key === page)!.label + '功能'}>
    {tabs.map(([path, name, target]) =>
      <a key={path} href={'#/' + path} aria-current={section === target ? 'page' : undefined}>{name}</a>)}
  </nav>;
}

function App() {
  const [user, setUser] = useState<User | null>(null);
  const [checking, setChecking] = useState(true);
  const [authError, setAuthError] = useState('');
  useEffect(() => {
    const expired = () => { setUser(null); };
    window.addEventListener('auth-expired', expired);
    if (!sessionStorage.getItem('evoquant-token')) setChecking(false);
    else apiGet<User>('/api/auth/me').then(setUser).catch(e => setAuthError(e.message)).finally(() => setChecking(false));
    return () => window.removeEventListener('auth-expired', expired);
  }, []);
  async function logout() {
    try { await apiPost('/api/auth/logout', {}); setAuthToken(null); setUser(null); window.location.hash = ''; }
    catch (e) { setAuthError((e as Error).message); }
  }
  const [route, setPage] = useState(() => readPage(window.location.hash));
  const admin = user?.role === 'admin';
  const { page: active, section, study, version } = visibleRoute(route, admin);
  const current = navItems.find(item => item.key === active)!;
  useEffect(() => {
    const updatePage = () => setPage(readPage(window.location.hash));
    window.addEventListener('hashchange', updatePage);
    return () => window.removeEventListener('hashchange', updatePage);
  }, []);
  useEffect(() => {
    window.scrollTo(0, 0);
  }, [active, section, study, version]);

  if (checking) return <main className="login-screen">正在验证登录…</main>;
  if (!user) return <Login onLogin={value => { setAuthError(''); setUser(value); }} />;

  const pages = {
    research: <Research key={study} id={study} admin={admin} />,
    timing: section === 'stocks' ? <StockAnalysis />
      : <StudyReplay key="timing" track="timing" id={study} version={version} />,
    portfolio: <StudyReplay key="portfolio" track="portfolio" id={study} version={version} />,
    system: section === 'users' && admin ? <Users /> : <DataHealth />,
  };

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark"><Activity size={24} /></div>
          <div>
            <div className="brand-name">EvoQuant</div>
            <div className="brand-subtitle">量化研究平台</div>
          </div>
        </div>
        <WorkspaceNav active={active} />
        <div className="sidebar-footer">
          <span className="status-dot" />
          美股 / A 股 · 研究模式
        </div>
      </aside>
      <main className="main">
        <header className="topbar">
          <div>
            <h1>{current.label}</h1>
            <p>{section ? sectionIntro[section] : current.intro}</p>
          </div>
          <div className="topbar-meta">
            <span>{user.username} · {user.role === "admin" ? "管理员" : "用户"}</span>
            <button className="small-button" type="button" onClick={logout}>退出登录</button>
          </div>
        </header>
        <section className="page-frame">{authError && <p className="auth-error" role="alert">{authError}</p>}
          <SectionNav page={active} section={section} admin={admin} />
          <Suspense fallback={<p className="empty-state" role="status">正在加载页面…</p>}>
            {pages[active]}
          </Suspense>
        </section>
      </main>
    </div>
  );
}

export default App;
