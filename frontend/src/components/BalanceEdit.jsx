import { useState } from "react";

import { API } from '../constants';
import { getToken, fmtMoney, currencySymbol } from '../utils';

/**
 * An account's balance: tap to set it.
 *
 * field="balance" is the tracked balance (what transactions move); setting it
 * records the jump. field="real_balance" is what the bank itself shows, compared
 * with the tracked one in Reconcile; it can be left blank to clear it.
 */
export default function BalanceEdit({ account, field = 'balance', onSaved, onToast, empty = 'Set', title, className = 'st-acc-balance' }) {
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState('');
  const [saving, setSaving] = useState(false);
  const clearable = field === 'real_balance';
  const current = account[field] ?? (clearable ? null : 0);
  const what = field === 'real_balance' ? 'real balance' : 'balance';

  const start = () => { setValue(current == null ? '' : String(current)); setEditing(true); };
  const save = async () => {
    const raw = String(value).trim();
    if (!raw && !clearable) return;
    const n = raw ? Number(raw) : null;
    if (n !== null && !Number.isFinite(n)) return;
    if (n === (current == null ? null : Number(current))) { setEditing(false); return; }
    setSaving(true);
    try {
      const res = await fetch(`${API}/accounts`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${getToken()}` },
        body: JSON.stringify({ account: account.account, [field]: n }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.success === false) throw new Error(data.message || `Server returned ${res.status}`);
      setEditing(false);
      onToast?.(n === null
        ? `✅ ${account.account}: ${what} cleared`
        : `✅ ${account.account} ${what} set to ${fmtMoney(n, account.currency)}`);
      onSaved?.();
    } catch (e) {
      onToast?.(`Couldn't save: ${e.message}`);
    } finally {
      setSaving(false);
    }
  };

  if (!editing) {
    return (
      <button className={`${className} st-balance-btn`} onClick={start} title={title || `Edit ${what}`}>
        {current == null ? empty : fmtMoney(current, account.currency)}
      </button>
    );
  }
  return (
    <span className="st-balance-edit">
      <span>{currencySymbol(account.currency).trim()}</span>
      <input
        autoFocus inputMode="decimal" value={value} disabled={saving}
        placeholder={clearable ? 'blank clears' : undefined}
        onChange={e => setValue(e.target.value)}
        onKeyDown={e => { if (e.key === 'Enter') save(); if (e.key === 'Escape') setEditing(false); }}
        onBlur={() => { if (!saving) setEditing(false); }}
      />
      <button onMouseDown={e => e.preventDefault()} onClick={save} disabled={saving} aria-label="Save">{saving ? '…' : '✓'}</button>
    </span>
  );
}
