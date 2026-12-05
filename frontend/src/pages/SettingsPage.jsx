import { useEffect, useMemo, useRef, useState } from 'react';
import { ACCENT_PALETTES } from '../constants';
import { useAccess } from '../access/AccessContext';
import { apiGet, apiPost, useMoneyMeta, EMPTY_META } from '../api/money';
import { API } from '../constants';
import { accountColor, fmt, getBankEmoji, getToken, isCcAccount, fmtMoney, balanceInRupees, rupeeEquivalent, totalsByCurrency, splitsByCurrency } from '../utils';
import { CardBudgetChip, MinBalanceChip, budgetUsed } from '../components/BalanceImpact';
import ReconciliationModal from '../components/ReconciliationModal';
import BudgetManagerModal from '../components/BudgetManagerModal';
import CategoryExclusionModal from '../components/CategoryExclusionModal';
import AddAccountModal from './settings-components/AddAccountModal';
import BalanceEdit from '../components/BalanceEdit';
import { searchRank } from '../utils/search';
import { VaultSettings } from '../components/Vault';

// Everything you can set on the web, in one place. [keywords] feed the search box.
const SECTIONS = [
  {
    id: 'accounts', icon: '🏦', title: 'Accounts', desc: 'Savings accounts and credit cards',
    keywords: 'bank banks savings credit card cards cc minimum min balance add new account',
    show: (a) => a.money.fullAccess,
  },
  {
    id: 'appearance', icon: '🎨', title: 'Appearance', desc: 'Theme and accent colour',
    keywords: 'theme dark light mode accent colour color palette look',
    show: () => true,
  },
  {
    id: 'money', icon: '💸', title: 'Money', desc: 'Budgets and hidden categories',
    keywords: 'budget budgets limits hidden categories exclude analytics',
    show: (a) => a.can('money', 'edit') && !a.isOwner,
  },
  {
    id: 'money', icon: '💸', title: 'Money & sync', desc: 'Google Sheets, reconciling, budgets and hidden categories',
    keywords: 'google sheets sheet sync balances transactions send reconcile budget budgets limits hidden categories exclude analytics',
    show: (a) => a.isOwner,
  },
  {
    id: 'invest', icon: '📈', title: 'Investments', desc: 'Keeping them private, and how Kite is valued',
    keywords: 'kite zerodha stocks shares mutual funds mf portfolio daily manual sync prices nav value private vault encrypt encryption passphrase privacy lock admin recovery key',
    // The vault is your own, so not while viewing someone else's data.
    show: (a) => a.can('invest', 'edit') && !a.raw?.viewing,
  },
  {
    id: 'sabdekho', icon: '🎬', title: 'SabDekho', desc: 'Films and Letterboxd',
    keywords: 'movies films letterboxd rss diary tv shows sabdekho',
    show: (a) => a.can('sabdekho'),
  },
  {
    id: 'nagapandi', icon: '✨', title: 'Nagapandi', desc: 'Your AI assistant',
    keywords: 'ai chat assistant nagapandi ask',
    show: (a) => a.isOwner,
  },
  {
    id: 'sharing', icon: '🤝', title: 'Sharing', desc: 'Let friends view your data',
    keywords: 'share sharing friends family view see read only partner',
    // Changing shares is about your own data, so not while viewing someone else's.
    show: (a) => !!a.email && !a.raw?.viewing,
  },
  {
    id: 'access', icon: '🛡️', title: 'People', desc: 'Who can sign in',
    keywords: 'access control people users invite admin roles email sign in',
    show: (a) => a.isAdmin,
  },
  {
    id: 'about', icon: 'ℹ️', title: 'About', desc: 'Version and signing out',
    keywords: 'version build about sign out logout log out email',
    show: () => true,
  },
];

const ROLE_LABELS = { owner: 'Owner', admin: 'Admin', member: 'Member', service: 'Service' };
const roleLabel = (role) => ROLE_LABELS[role] || role;

export default function SettingsPage(props) {
  const access = useAccess();
  const [query, setQuery] = useState('');
  const [toast, setToast] = useState('');
  const sections = useMemo(() => SECTIONS.filter(s => s.show(access)), [access]);
  const shown = useMemo(() => {
    return searchRank(sections, query, s => `${s.title} ${s.desc} ${s.keywords}`);
  }, [sections, query]);
  const [active, setActive] = useState(null);
  const rootRef = useRef(null);
  const navRef = useRef(null);

  // The nav follows the section being read; the last one wins once the page is scrolled to the end.
  useEffect(() => {
    const scroller = rootRef.current?.closest('.page-body');
    if (!scroller) return undefined;
    const spy = () => {
      const els = shown.map(s => document.getElementById(`st-${s.id}`)).filter(Boolean);
      if (!els.length) return;
      const top = scroller.getBoundingClientRect().top + scroller.clientHeight * 0.35;
      const atEnd = scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 4;
      let current = els[0];
      for (const el of els) if (el.getBoundingClientRect().top <= top) current = el;
      if (atEnd) current = els[els.length - 1];
      setActive(current.id.slice(3));
    };
    spy();
    scroller.addEventListener('scroll', spy, { passive: true });
    return () => scroller.removeEventListener('scroll', spy);
  }, [shown]);

  // On a phone the nav is a row of chips: keep the current one in view. Only the row scrolls.
  useEffect(() => {
    const list = navRef.current;
    const chip = list?.querySelector('.st-nav-item.on');
    if (!chip || list.scrollWidth <= list.clientWidth) return;
    const offset = chip.getBoundingClientRect().left - list.getBoundingClientRect().left;
    list.scrollTo({ left: list.scrollLeft + offset - (list.clientWidth - chip.offsetWidth) / 2, behavior: 'smooth' });
  }, [active]);

  useEffect(() => {
    if (!toast) return undefined;
    const t = setTimeout(() => setToast(''), 3500);
    return () => clearTimeout(t);
  }, [toast]);

  const jump = (id) => {
    document.getElementById(`st-${id}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  return (
    <div className="st-page" ref={rootRef}>
      <Profile access={access} onLogout={props.logout} />

      <div className="st-layout">
        <aside className="st-nav">
          <label className="st-search">
            <span aria-hidden="true">🔍</span>
            <input value={query} onChange={e => setQuery(e.target.value)} placeholder="Search settings" aria-label="Search settings" />
            {query && <button type="button" onClick={() => setQuery('')} aria-label="Clear search">×</button>}
          </label>
          <nav className="st-nav-list" aria-label="Settings sections" ref={navRef}>
            {shown.map(s => (
              <button
                key={s.id}
                className={`st-nav-item ${active === s.id ? 'on' : ''}`}
                aria-current={active === s.id ? 'true' : undefined}
                onClick={() => jump(s.id)}
              >
                <span className="st-nav-icon">{s.icon}</span>
                <span>{s.title}</span>
              </button>
            ))}
          </nav>
        </aside>

        <div className="st-content">
          {shown.length === 0 && (
            <div className="st-card st-empty">
              <span>🔎</span>
              No settings match “{query}”.
            </div>
          )}
          {shown.map(s => (
            <section key={s.id} id={`st-${s.id}`} className="st-section">
              <header className="st-section-head">
                <span className="st-section-icon">{s.icon}</span>
                <div>
                  <h2>{s.title}</h2>
                  <p>{s.desc}</p>
                </div>
              </header>
              {s.id === 'accounts' && <AccountsSection accounts={props.accounts} onRefresh={props.onRefresh} onToast={setToast} />}
              {s.id === 'appearance' && <AppearanceSection {...props} />}
              {s.id === 'money' && <MoneySection {...props} full={access.isOwner} onToast={setToast} />}
              {s.id === 'invest' && <InvestSection onRefresh={props.onRefresh} onToast={setToast} kite={access.isOwner} />}
              {s.id === 'sabdekho' && <SabDekhoSection {...props} canSync={access.can('sabdekho', 'edit')} />}
              {s.id === 'nagapandi' && <NagapandiSection {...props} />}
              {s.id === 'sharing' && <SharingSection viewAs={props.viewAs} onSwitchView={props.onSwitchView} onToast={setToast} />}
              {s.id === 'access' && <AccessSection onOpen={props.onOpenAccessControl} />}
              {s.id === 'about' && <AboutSection access={access} onLogout={props.logout} />}
            </section>
          ))}
        </div>
      </div>

      {toast && <div className="rt-toast st-toast" role="status" onClick={() => setToast('')}>{toast}</div>}
    </div>
  );
}

// ── Pieces ───────────────────────────────────────────────────────────────────

function Profile({ access, onLogout }) {
  const email = access.email || 'Signed in';
  return (
    <div className="st-profile">
      <span className="st-avatar">{(email[0] || '?').toUpperCase()}</span>
      <div className="st-profile-text">
        <span className="st-kicker">Signed in as</span>
        <b>{email}</b>
        <span className="st-role">{roleLabel(access.role)}</span>
      </div>
      <button className="st-profile-out" onClick={() => onLogout()}>Sign out</button>
    </div>
  );
}

function Row({ icon, title, desc, children, status }) {
  return (
    <div className="st-row">
      <span className="st-row-icon">{icon}</span>
      <div className="st-row-text">
        <b>{title}</b>
        {desc && <span>{desc}</span>}
        {status && <span className={`st-status ${status.kind || ''}`}>{status.text}</span>}
      </div>
      {children && <div className="st-row-action">{children}</div>}
    </div>
  );
}

function Toggle({ on, onChange, label }) {
  return (
    <button type="button" role="switch" aria-checked={on} aria-label={label} className="st-toggle" onClick={onChange}>
      <span className={`toggle-switch ${on ? 'active' : ''}`}><span className="toggle-knob" /></span>
    </button>
  );
}

// ── Accounts ─────────────────────────────────────────────────────────────────

function AccountsSection({ accounts = [], onRefresh, onToast }) {
  const [adding, setAdding] = useState(false);
  const [hidden, setHidden] = useState([]);
  const [busy, setBusy] = useState('');
  const byName = (a, b) => a.account.localeCompare(b.account);
  const savings = accounts.filter(a => !isCcAccount(a.account)).sort(byName);
  const cards = accounts.filter(a => isCcAccount(a.account)).sort(byName);
  // In rupees: accounts in another currency at today's rate.
  const total = savings.filter(a => a.balance_tracked).reduce((sum, a) => sum + balanceInRupees(a), 0);
  // Accounts in more than one currency: a total for each, side by side.
  const byCurrency = totalsByCurrency(savings.filter(a => a.balance_tracked));
  const split = splitsByCurrency(byCurrency);
  const names = useMemo(() => new Set(accounts.map(a => a.account.toLowerCase())), [accounts]);

  // Accounts deleted while they had transactions: hidden, history kept.
  const loadHidden = () => apiGet('/accounts?include_archived=1')
    .then(all => setHidden(Array.isArray(all) ? all.filter(a => a.archived).sort(byName) : []))
    .catch(() => setHidden([]));
  useEffect(() => { loadHidden(); }, [accounts]); // eslint-disable-line react-hooks/exhaustive-deps

  const send = async (method, path, body) => {
    const res = await fetch(`${API}${path}`, {
      method,
      headers: { ...(body ? { 'Content-Type': 'application/json' } : {}), 'Authorization': `Bearer ${getToken()}` },
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.success === false) throw new Error(data.message || `Server returned ${res.status}`);
    return data;
  };

  const remove = async (a) => {
    const ok = window.confirm(
      `Delete ${a.account}?\n\n`
      + 'If it has transactions, it is hidden instead: it leaves your balances and account lists, '
      + 'its transactions stay in your history, and you can bring it back under Deleted accounts.'
    );
    if (!ok) return;
    setBusy(a.account);
    try {
      const data = await send('DELETE', `/accounts?account=${encodeURIComponent(a.account)}`);
      onToast(data.deleted
        ? `🗑️ ${a.account} deleted`
        : `🗑️ ${a.account} hidden; its ${data.transactions} ${data.transactions === 1 ? 'transaction stays' : 'transactions stay'}`);
      onRefresh();
    } catch (e) {
      onToast(`Couldn't delete: ${e.message}`);
    } finally {
      setBusy('');
    }
  };

  const restore = async (a) => {
    setBusy(a.account);
    try {
      await send('PUT', '/accounts', { account: a.account, archived: false });
      onToast(`✅ ${a.account} is back`);
      onRefresh();
    } catch (e) {
      onToast(`Couldn't restore: ${e.message}`);
    } finally {
      setBusy('');
    }
  };

  const deleteButton = (a) => (
    <button
      className="st-acc-del" onClick={() => remove(a)} disabled={busy === a.account}
      title={`Delete ${a.account}`} aria-label={`Delete ${a.account}`}
    >🗑️</button>
  );

  return (
    <div className="st-card">
      <div className="st-acc-summary">
        <div className="st-acc-total">
          <span className="st-kicker">In your savings</span>
          {split
            ? <div className="st-acc-totals">{byCurrency.map(([code, sum]) => <b key={code}>{fmtMoney(sum, code)}</b>)}</div>
            : <b>{fmt(total)}</b>}
          <span className="st-muted">
            {split && `≈ ${fmt(total)} altogether · `}
            {savings.length} {savings.length === 1 ? 'account' : 'accounts'} · {cards.length} {cards.length === 1 ? 'card' : 'cards'}
          </span>
        </div>
        <button className="action-btn" onClick={() => setAdding(true)}>＋ Add account</button>
      </div>

      <div className="st-subhead">Savings accounts</div>
      <div className="st-list">
        {savings.length === 0 && <div className="st-muted st-pad">No savings accounts yet.</div>}
        {savings.map(a => (
          <div key={a.account} className="st-acc-row" style={{ '--acc': accountColor(a.account) || 'var(--accent)' }}>
            <span className="st-acc-badge">{getBankEmoji(a.account)}</span>
            <b className="st-acc-name" title={a.account}>{a.account}</b>
            {a.balance_tracked && (
              <span className="st-acc-amounts">
                <BalanceEdit account={a} onSaved={onRefresh} onToast={onToast} />
                {rupeeEquivalent(a.balance, a) && <small className="st-acc-inr">{rupeeEquivalent(a.balance, a)}</small>}
              </span>
            )}
            <div className="st-acc-meta">
              {a.balance_tracked ? (
                <>
                  <MinBalanceChip account={a.account} min={a.min_balance} editable onSaved={onRefresh} currency={a.currency} />
                  <span className={`st-real-chip${a.real_balance == null ? ' unset' : ''}`} title="What the bank app shows; compared in Reconcile">
                    {a.real_balance != null && 'Bank shows'}
                    <BalanceEdit
                      account={a} field="real_balance" className="st-real-btn" empty="+ Set bank balance"
                      title="What the bank app shows; compared in Reconcile" onSaved={onRefresh} onToast={onToast}
                    />
                  </span>
                </>
              ) : <span className="st-muted">Balance not tracked</span>}
            </div>
            {deleteButton(a)}
          </div>
        ))}
      </div>

      <div className="st-subhead">Credit cards</div>
      <div className="st-list">
        {cards.length === 0 && <div className="st-muted st-pad">No credit cards yet.</div>}
        {cards.map(a => (
          <div key={a.account} className="st-acc-row" style={{ '--acc': accountColor(a.account) }}>
            <span className="st-acc-badge">💳</span>
            <b className="st-acc-name" title={a.account}>{a.account}</b>
            <div className="st-acc-meta">
              <CardBudgetChip account={a.account} budget={a.monthly_budget} used={budgetUsed(a)} editable onSaved={onRefresh} currency={a.currency} />
            </div>
            {a.used_this_month != null && (
              <span className="st-card-used st-acc-amounts" title="Used this month; starts again on the 1st">
                {a.used_this_month > 0 ? `−${fmtMoney(a.used_this_month, a.currency)}` : fmtMoney(0, a.currency)}
                {rupeeEquivalent(-a.used_this_month, a) && <small>{rupeeEquivalent(-a.used_this_month, a)}</small>}
                <small>this month</small>
              </span>
            )}
            {deleteButton(a)}
          </div>
        ))}
      </div>

      {hidden.length > 0 && (
        <>
          <div className="st-subhead">Deleted accounts</div>
          <div className="st-list">
            {hidden.map(a => (
              <div key={a.account} className="st-acc-row st-acc-hidden" style={{ '--acc': 'var(--border2)' }}>
                <span className="st-acc-badge">{isCcAccount(a.account) ? '💳' : getBankEmoji(a.account)}</span>
                <b className="st-acc-name" title={a.account}>{a.account}</b>
                <div className="st-acc-meta"><span className="st-muted">Hidden · its transactions are kept</span></div>
                <button className="action-btn st-acc-restore st-acc-amounts" onClick={() => restore(a)} disabled={busy === a.account}>
                  {busy === a.account ? '…' : 'Restore'}
                </button>
              </div>
            ))}
          </div>
        </>
      )}

      {adding && (
        <AddAccountModal
          existingNames={names}
          onClose={() => setAdding(false)}
          onAdded={(account) => {
            setAdding(false);
            onToast(`✅ ${account.account} added`);
            onRefresh();
          }}
        />
      )}
    </div>
  );
}

// ── Appearance ───────────────────────────────────────────────────────────────

function AppearanceSection({ theme, setTheme, accent, setAccent }) {
  return (
    <div className="st-card">
      <div className="st-subhead first">Theme</div>
      <div className="st-theme-grid">
        {[['dark', '🌙', 'Dark'], ['light', '☀️', 'Light']].map(([id, icon, label]) => (
          <button key={id} className={`st-theme ${id} ${theme === id ? 'on' : ''}`} onClick={() => setTheme(id)} aria-pressed={theme === id}>
            <span className="st-theme-preview" aria-hidden="true">
              <i className="side" /><i className="hero" /><i className="row" /><i className="row short" />
            </span>
            <span className="st-theme-label">
              <span>{icon} {label}</span>
              <span className="st-check" aria-hidden="true">✓</span>
            </span>
          </button>
        ))}
      </div>

      <div className="st-subhead">Accent colour</div>
      <div className="st-accents">
        {ACCENT_PALETTES.map(p => (
          <button
            key={p.id}
            className={`st-accent ${accent === p.id ? 'on' : ''}`}
            style={{ '--swatch': p.color }}
            onClick={() => setAccent(p.id)}
            aria-pressed={accent === p.id}
          >
            <span className="st-accent-dot">{accent === p.id ? '✓' : ''}</span>
            <span>{p.label}</span>
          </button>
        ))}
      </div>
    </div>
  );
}

// ── Money & sync ─────────────────────────────────────────────────────────────

function MoneySection({ accounts = [], budgets = [], refreshBudgets, onRefresh, dataVersion, full, onToast }) {
  const meta = useMoneyMeta(dataVersion).data || EMPTY_META;
  const [pending, setPending] = useState(null);
  const [balanceSync, setBalanceSync] = useState({ busy: false, status: null });
  const [txSync, setTxSync] = useState({ busy: false, status: null });
  const [open, setOpen] = useState(null); // 'reconcile' | 'budgets' | 'categories'

  const checkPending = () => {
    if (!full) return;
    apiGet('/sync/check-transactions').then(r => { if (r.success) setPending(r.count); }).catch(() => {});
  };
  useEffect(checkPending, [full, dataVersion]); // eslint-disable-line react-hooks/exhaustive-deps

  const syncBalances = async () => {
    setBalanceSync({ busy: true, status: { text: 'Reading the Sheet…' } });
    try {
      const res = await apiPost('/sync/sheet-balances', {});
      if (!res.success) throw new Error(res.message || 'Sheet sync failed');
      await onRefresh();
      setBalanceSync({ busy: false, status: { kind: 'ok', text: `Updated ${res.updated} ${res.updated === 1 ? 'account' : 'accounts'}` } });
    } catch (e) {
      setBalanceSync({ busy: false, status: { kind: 'error', text: e.message } });
    }
  };

  const sendToSheets = async () => {
    const total = pending || 0;
    let sent = 0;
    setTxSync({ busy: true, status: { text: `Sending 0 of ${total}…`, progress: 0 } });
    try {
      for (let more = true; more;) {
        const res = await apiPost('/sync/db-to-sheets', {});
        if (!res.success) throw new Error(res.message || 'Sending failed');
        sent += res.synced_count || 0;
        more = res.has_more;
        setTxSync({ busy: true, status: { text: `Sending ${sent} of ${total}…`, progress: total ? sent / total : 0 } });
      }
      setTxSync({ busy: false, status: { kind: 'ok', text: `Sent ${sent} ${sent === 1 ? 'transaction' : 'transactions'}` } });
      onToast(`✅ Sent ${sent} to Google Sheets`);
    } catch (e) {
      setTxSync({ busy: false, status: { kind: 'error', text: `${e.message}${sent ? ` (after sending ${sent})` : ''}` } });
    }
    checkPending();
  };

  const excluded = meta.excluded_headings.length;

  return (
    <div className="st-card st-rows">
      {full && (
        <>
          <Row
            icon="📥" title="Balances from Google Sheet"
            desc="Pull each bank's real balance from your Sheet, to reconcile against."
            status={balanceSync.status}
          >
            <button className="action-btn secondary" onClick={syncBalances} disabled={balanceSync.busy}>
              {balanceSync.busy ? 'Syncing…' : 'Sync now'}
            </button>
          </Row>
          <Row
            icon="📤" title="Transactions to Google Sheets"
            desc={pending == null ? 'Checking what’s waiting…' : pending === 0 ? 'Everything is in the Sheet.' : `${pending} waiting to be sent.`}
            status={txSync.status}
          >
            <button className={`action-btn ${pending ? '' : 'secondary'}`} onClick={sendToSheets} disabled={txSync.busy || !pending}>
              {txSync.busy ? 'Sending…' : pending ? `Send ${pending}` : 'Up to date'}
            </button>
          </Row>
          {txSync.busy && (
            <div className="st-progress" aria-hidden="true"><span style={{ width: `${Math.round((txSync.status?.progress || 0) * 100)}%` }} /></div>
          )}
          <Row icon="⚖️" title="Reconcile balances" desc="Compare the balances here with your bank's, and see what to fix.">
            <button className="action-btn secondary" onClick={() => setOpen('reconcile')}>Open</button>
          </Row>
        </>
      )}
      <Row
        icon="🎯" title="Budgets"
        desc={budgets.length ? `${budgets.length} monthly ${budgets.length === 1 ? 'limit' : 'limits'} set` : 'Monthly limits for your categories'}
      >
        <button className="action-btn secondary" onClick={() => setOpen('budgets')}>Manage</button>
      </Row>
      <Row
        icon="🙈" title="Hidden categories"
        desc={excluded ? `${excluded} left out of the analytics` : 'Leave categories out of the analytics'}
      >
        <button className="action-btn secondary" onClick={() => setOpen('categories')}>Manage</button>
      </Row>

      {open === 'reconcile' && <ReconciliationModal accounts={accounts} onClose={() => setOpen(null)} onRefresh={onRefresh} />}
      {open === 'budgets' && (
        <BudgetManagerModal allHeadings={meta.headings} budgets={budgets} onClose={() => setOpen(null)} onRefresh={refreshBudgets} />
      )}
      {open === 'categories' && (
        <CategoryExclusionModal
          excludedHeadings={meta.excluded_headings}
          allHeadings={meta.headings}
          onClose={() => setOpen(null)}
          onRefresh={onRefresh}
        />
      )}
    </div>
  );
}

// ── Investments ──────────────────────────────────────────────────────────────

const KITE_MODES = [
  ['manual', 'Manual', 'Their worth changes when you sync Kite.'],
  ['daily', 'Daily', 'Repriced every day. Sync Kite after you buy or sell.'],
];

function InvestSection({ onRefresh, onToast, kite }) {
  const [mode, setMode] = useState(null);
  useEffect(() => {
    if (!kite) return;
    apiGet('/auth/me').then(r => setMode(r.settings?.kite_valuation || 'manual')).catch(() => setMode('manual'));
  }, [kite]);

  const pick = async (next) => {
    if (next === mode) return;
    const before = mode;
    setMode(next);
    try {
      const res = await fetch(`${API}/me/settings`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${getToken()}` },
        body: JSON.stringify({ kite_valuation: next }),
      }).then(r => r.json());
      if (!res.success) throw new Error(res.message || "Couldn't save");
      // Today's prices show up on the Investments page straight away.
      if (next === 'daily') onRefresh();
    } catch (e) {
      setMode(before);
      onToast(e.message);
    }
  };

  return (
    <div className="st-card st-rows">
      <VaultSettings Row={Row} onRefresh={onRefresh} onToast={onToast} />
      {kite && <Row icon="🪁" title="Kite holdings" desc={KITE_MODES.find(([id]) => id === mode)?.[2] || ' '}>
        <div className="ac-seg" role="radiogroup" aria-label="Kite holdings">
          {KITE_MODES.map(([id, label]) => (
            <button
              key={id} type="button" role="radio" aria-checked={mode === id} disabled={!mode}
              className={`ac-seg-btn ${mode === id ? 'active' : ''}`} onClick={() => pick(id)}
            >
              {label}
            </button>
          ))}
        </div>
      </Row>}
    </div>
  );
}

// ── SabDekho, Nagapandi, access, about ───────────────────────────────────────

function lbxStatus(text) {
  if (!text) return null;
  const kind = /error|fail/i.test(text) ? 'error' : /^synced/i.test(text) ? 'ok' : '';
  return { text, kind };
}

function SabDekhoSection({ showMovies, toggleShowMovies, canSync, lbxUsername, setLbxUsername, lbxSyncing, lbxSyncStatus, syncLetterboxd }) {
  return (
    <div className="st-card st-rows">
      <Row icon="🎬" title="Films" desc="Show films alongside TV shows in SabDekho.">
        <Toggle on={showMovies} onChange={toggleShowMovies} label="Films" />
      </Row>
      {showMovies && canSync && (
        <Row icon="📼" title="Letterboxd" desc="Bring in your diary from Letterboxd's RSS feed." status={lbxStatus(lbxSyncStatus)}>
          <form className="st-inline-form" onSubmit={e => { e.preventDefault(); syncLetterboxd(); }}>
            <input value={lbxUsername} onChange={e => setLbxUsername(e.target.value)} placeholder="Username" aria-label="Letterboxd username" />
            <button className="action-btn secondary" type="submit" disabled={lbxSyncing}>{lbxSyncing ? 'Syncing…' : 'Sync'}</button>
          </form>
        </Row>
      )}
      {showMovies && canSync && <LetterboxdImport />}
    </div>
  );
}

// Letterboxd's page that makes the export ZIP (signed in there).
const LETTERBOXD_EXPORT = 'https://letterboxd.com/user/exportdata';

/** A Letterboxd data export (its ZIP, or diary.csv) into the diary, with progress. */
function LetterboxdImport() {
  const [status, setStatus] = useState(null);
  const [busy, setBusy] = useState(false);
  const fileRef = useRef(null);

  const run = async (file) => {
    if (!file) return;
    setBusy(true);
    setStatus({ text: 'Reading your export…' });
    try {
      const form = new FormData();
      form.append('file', file);
      const res = await fetch(`${API}/movies/import/letterboxd`, {
        method: 'POST', headers: { 'Authorization': `Bearer ${getToken()}` }, body: form,
      });
      if (!res.ok && !res.body) throw new Error(`Server returned ${res.status}`);
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '', last = null;
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split('\n');
        buffer = lines.pop();
        for (const line of lines.filter(l => l.trim())) {
          last = JSON.parse(line);
          if (last.status && last.status !== 'complete') setStatus({ text: last.status });
        }
      }
      if (buffer.trim()) last = JSON.parse(buffer);
      if (!last || last.success === false) throw new Error(last?.message || "Couldn't import");
      const parts = [`${last.added_logs} ${last.added_logs === 1 ? 'watch' : 'watches'} added`];
      if (last.marked_watched) parts.push(`${last.marked_watched} more films marked watched`);
      if (last.updated_logs) parts.push(`${last.updated_logs} filled in`);
      if (last.skipped) parts.push(`${last.skipped} not found`);
      setStatus({ kind: 'ok', text: parts.join(' · ') });
      window.dispatchEvent(new Event('dt:letterboxd-synced'));
    } catch (e) {
      setStatus({ kind: 'error', text: e.message });
    } finally {
      setBusy(false);
      if (fileRef.current) fileRef.current.value = '';
    }
  };

  return (
    <Row
      icon="📦" title="Import Letterboxd export" status={status}
      desc={<>Your whole diary, with ratings, reviews, likes and tags. Watches tagged theatre or cinema count as theatre trips. <a href={LETTERBOXD_EXPORT} target="_blank" rel="noreferrer">Download your export ↗</a></>}
    >
      <input ref={fileRef} type="file" accept=".zip,.csv" hidden onChange={e => run(e.target.files[0])} />
      <button className="action-btn secondary" onClick={() => fileRef.current?.click()} disabled={busy}>
        {busy ? 'Importing…' : 'Choose file'}
      </button>
    </Row>
  );
}

function NagapandiSection({ enableNagapandi, toggleNagapandi }) {
  return (
    <div className="st-card st-rows">
      <Row icon="✨" title="Nagapandi AI" desc="The chat bubble, and answers from Nagapandi in search (Ctrl K).">
        <Toggle on={enableNagapandi} onChange={toggleNagapandi} label="Nagapandi AI" />
      </Row>
    </div>
  );
}

const SHARE_MODULES = [
  ['money', '💰', 'Money'],
  ['gym', '🌱', 'Routines'],
  ['invest', '📈', 'Investments'],
  ['sabdekho', '📺', 'SabDekho'],
];

function ModuleChips({ value, onToggle, disabled }) {
  return (
    <div className="st-chips">
      {SHARE_MODULES.map(([id, icon, label]) => (
        <button
          key={id}
          type="button"
          className={`st-chip ${value.includes(id) ? 'on' : ''}`}
          aria-pressed={value.includes(id)}
          disabled={disabled}
          onClick={() => onToggle(id)}
        >
          <span aria-hidden="true">{icon}</span>{label}
        </button>
      ))}
    </div>
  );
}

/** Your data, view-only, for the people you choose; and what's shared with you. */
function SharingSection({ viewAs, onSwitchView, onToast }) {
  const [mine, setMine] = useState(null);
  const [withMe, setWithMe] = useState([]);
  const [email, setEmail] = useState('');
  const [picked, setPicked] = useState(['money']);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const load = () => apiGet('/shares')
    .then(r => { if (r.success) { setMine(r.mine); setWithMe(r.with_me); } })
    .catch(() => setMine([]));
  useEffect(() => { load(); }, []);

  const save = async (viewer, modules) => {
    const res = await fetch(`${API}/shares/${encodeURIComponent(viewer)}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${getToken()}` },
      body: JSON.stringify({ modules }),
    }).then(r => r.json());
    if (!res.success) throw new Error(res.message || "Couldn't save");
  };

  const add = async (e) => {
    e.preventDefault();
    const viewer = email.trim().toLowerCase();
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(viewer)) { setError('Enter a valid email'); return; }
    if (!picked.length) { setError('Pick something to share'); return; }
    setBusy(true); setError('');
    try {
      await save(viewer, picked);
      setEmail('');
      onToast(`✅ Shared with ${viewer}`);
      load();
    } catch (err) { setError(err.message); } finally { setBusy(false); }
  };

  const toggle = async (share, id) => {
    const modules = share.modules.includes(id) ? share.modules.filter(m => m !== id) : [...share.modules, id];
    setMine(list => modules.length
      ? list.map(s => (s.viewer === share.viewer ? { ...s, modules } : s))
      : list.filter(s => s.viewer !== share.viewer));
    try { await save(share.viewer, modules); } catch (err) { onToast(err.message); load(); }
  };

  const stop = async (share) => {
    setMine(list => list.filter(s => s.viewer !== share.viewer));
    try { await save(share.viewer, []); onToast(`Stopped sharing with ${share.viewer}`); } catch (err) { onToast(err.message); load(); }
  };

  const labels = (modules) => SHARE_MODULES.filter(([id]) => modules.includes(id)).map(([, icon, label]) => `${icon} ${label}`).join('  ·  ');

  return (
    <div className="st-card">
      <form className="st-share-add" onSubmit={add}>
        <div className="st-inline-form">
          <input
            type="email" value={email} placeholder="Friend's email" aria-label="Friend's email"
            onChange={e => { setEmail(e.target.value); setError(''); }}
          />
          <button className="action-btn" type="submit" disabled={busy || !email.trim()}>{busy ? 'Sharing…' : 'Share'}</button>
        </div>
        <ModuleChips value={picked} onToggle={id => setPicked(p => (p.includes(id) ? p.filter(m => m !== id) : [...p, id]))} />
        {error && <span className="st-hint error">{error}</span>}
      </form>

      {mine && mine.length > 0 && (
        <>
          <div className="st-subhead">They can view</div>
          <div className="st-share-list">
            {mine.map(share => (
              <div key={share.viewer} className="st-share-row">
                <div className="st-share-head">
                  <span className="st-avatar sm">{share.viewer[0].toUpperCase()}</span>
                  <b>{share.viewer}</b>
                  <button className="st-share-x" onClick={() => stop(share)} aria-label={`Stop sharing with ${share.viewer}`}>×</button>
                </div>
                <ModuleChips value={share.modules} onToggle={id => toggle(share, id)} />
              </div>
            ))}
          </div>
        </>
      )}

      {withMe.length > 0 && (
        <>
          <div className="st-subhead">Shared with you</div>
          <div className="st-share-list">
            {withMe.map(share => (
              <div key={share.owner} className="st-share-row inline">
                <span className="st-avatar sm">{share.owner[0].toUpperCase()}</span>
                <div className="st-row-text">
                  <b>{share.owner}</b>
                  <span>{labels(share.modules)}</span>
                </div>
                {viewAs === share.owner
                  ? <span className="st-muted">Viewing</span>
                  : <button className="action-btn secondary" onClick={() => onSwitchView(share.owner)}>View</button>}
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  );
}

function AccessSection({ onOpen }) {
  return (
    <div className="st-card st-rows">
      <Row icon="🛡️" title="People" desc="Add or remove who can sign in. Everyone has their own data.">
        <button className="action-btn secondary" onClick={onOpen}>Manage</button>
      </Row>
    </div>
  );
}

function AboutSection({ access, onLogout }) {
  return (
    <div className="st-card st-rows">
      <Row icon="🧩" title="Version" desc={`${__COMMIT_SHA__} · built ${__BUILD_TIME__}`} />
      <Row icon="👤" title="Signed in" desc={`${access.email || 'Unknown'} · ${roleLabel(access.role)}`}>
        <button className="action-btn secondary st-danger" onClick={() => onLogout()}>Sign out</button>
      </Row>
    </div>
  );
}
