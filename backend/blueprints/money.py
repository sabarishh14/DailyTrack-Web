from flask import Blueprint, request, jsonify
from datetime import datetime, date, timedelta, timezone
import os
import re
import json
import pytz
import requests
import threading
import pandas as pd
from sqlalchemy.dialects.postgresql import insert as pg_insert
from extensions import (
    db,
    SHEETS_URL, JWT_SECRET, ALLOWED_EMAILS, ADMIN_USER, ADMIN_PASS,
    KITE_API_KEY, KITE_API_SECRET, TMDB_API_KEY,
)
from models import *
from access import require_api_key, require_admin, require_access, current_access, owner_only
from tenancy import data_owner

from push import send_card_budget_alert, send_low_balance_alert
import currencies
from blueprints.media import invalidate_stats_cache, _perform_rss_sync_generator, fetch_tmdb_movie_details, letterboxd_username

money_bp = Blueprint("money", __name__)

def post_to_sheets_later(payload, timeout=15):
    """Tell the Sheet about a change without making the request wait for it.
    Called after the DB commit, so the app never waits on (or rolls back for)
    Apps Script; a failed post is only logged, as it was before."""
    def send():
        try:
            requests.post(SHEETS_URL, json=payload, timeout=timeout)
        except Exception as e:
            print(f"Failed to sync {payload.get('type')} to sheets: {e}")
    threading.Thread(target=send, daemon=True).start()

def is_cc_account(acc_name):
    """Check if account is a credit card account (starts with 'CC')."""
    return bool(acc_name and acc_name.strip().upper().startswith("CC"))

TX_TYPES = ("Debit", "Credit", "Savings", "Investment")
_TX_TYPE_BY_LOWER = {t.lower(): t for t in TX_TYPES}

def normalize_tx_type(raw):
    """The canonical spelling of a transaction type, or None if it isn't one."""
    return _TX_TYPE_BY_LOWER.get(str(raw or "").strip().lower())

def _invalid_types(items):
    bad = sorted({str(i.get('type')) for i in items if not normalize_tx_type(i.get('type'))})
    if not bad:
        return None
    return jsonify({"success": False, "code": "INVALID_TYPE",
                    "message": f"Unknown transaction type: {', '.join(bad)}. Use one of {', '.join(TX_TYPES)}."}), 400

def own_account(name):
    """The signed-in person's account called name, or None. session.get reuses one
    already loaded in this request, so a batch touching one account doesn't
    re-select it for every transaction."""
    if not name:
        return None
    return db.session.get(Account, {"owner_email": data_owner(), "account": name})

def new_transaction_ids(count):
    """Ids for count new transactions: epoch milliseconds like before (they order
    entries within a day), moved past any already taken, since ids are shared by
    everyone and two people can save in the same millisecond."""
    now = int(datetime.now().timestamp() * 1000)
    taken = (db.session.query(db.func.max(Transaction.id)).filter(Transaction.id >= now)
             .execution_options(all_owners=True).scalar())
    start = max(now, (taken or 0) + 1)
    return list(range(start, start + count))

def apply_balance(account_name, tx_type, amount, undo=False):
    """Move a tracked account's balance for one transaction: Credit adds, every
    other type takes money out. undo=True reverses an earlier application."""
    if is_cc_account(account_name):
        return
    account = own_account(account_name)
    if not account or not account.balance_tracked:
        return
    delta = float(amount) if normalize_tx_type(tx_type) == "Credit" else -float(amount)
    account.balance = round((account.balance or 0) + (-delta if undo else delta), 2)

def native_amount(tx):
    """What a transaction moved in its account's own currency (balances, card use)."""
    return tx.original_amount if tx.original_amount is not None else tx.amount

# The same in SQL, for sums over an account's transactions.
NATIVE_AMOUNT = db.func.coalesce(Transaction.original_amount, Transaction.amount)

def priced(account_name, amount, previous=None):
    """A transaction's stored amount fields for `amount` in its account's
    currency: rupees in `amount` (what budgets, the analyser and Sheets add up)
    and, on a foreign account, what was entered and the rate used. An edit that
    keeps the currency keeps its rate, so its rupees move only with the amount.
    Raises currencies.RateUnavailable when there's no rate to use."""
    account = own_account(account_name)
    code = (account.currency if account else None) or currencies.HOME
    amount = round(float(amount), 2)
    if code == currencies.HOME:
        return {"amount": amount, "original_amount": None, "currency": None, "fx_rate": None}
    keep = previous is not None and previous.currency == code and previous.fx_rate
    fx = previous.fx_rate if keep else currencies.rate(code)
    return {"amount": round(amount * fx, 2), "original_amount": amount, "currency": code, "fx_rate": fx}

def _entered_amount(tx, data):
    """An edit's amount, in its account's currency. An app from before
    currencies sends back the rupees it showed: unchanged on the same foreign
    account, that means the amount as it was entered."""
    entered = float(data['amount'])
    if tx.original_amount is not None and data.get('account') == tx.account and entered == float(tx.amount):
        return float(tx.original_amount)
    return entered

def _set_amount(tx, entered):
    for field, value in priced(tx.account, entered, previous=tx).items():
        setattr(tx, field, value)
def set_balance(account, new_balance, reason):
    """Set a balance by hand, recording the jump so running balances in the
    transactions table stay right for rows from before it."""
    new_balance = round(float(new_balance), 2)
    delta = round(new_balance - float(account.balance or 0), 2)
    if delta and account.balance_tracked:
        db.session.add(BalanceAdjustment(
            id=int(datetime.now().timestamp() * 1000),
            account=account.account,
            date=datetime.now(pytz.timezone('Asia/Kolkata')).date(),
            delta=delta,
            reason=reason,
        ))
    account.balance = new_balance

def _balance_snapshot(account_names):
    """Current balance of each tracked, non-CC account among account_names."""
    names = [n for n in account_names if n and not is_cc_account(n)]
    if not names:
        return {}
    return {acc.account: acc.balance or 0
            for acc in Account.query.filter(Account.account.in_(names)).all()
            if acc.balance_tracked}

def _balance_changes(before):
    """Per-account before/after for the add response, so the client can show
    what a transaction left behind and whether it crossed the floor."""
    if not before:
        return []
    db.session.flush()
    accounts = Account.query.filter(Account.account.in_(list(before))).all()
    return [{
        "account": acc.account,
        "before": before[acc.account],
        "after": acc.balance or 0,
        "min_balance": acc.min_balance,
        "below_min": acc.min_balance is not None and (acc.balance or 0) < acc.min_balance,
        "currency": acc.currency or currencies.HOME,
    } for acc in sorted(accounts, key=lambda a: a.account)]

# Account lists come most used first: by use in the last few months (so a card
# put away drops down), then over all time, then by name.
RECENT_USE_DAYS = 90

def use_since():
    return datetime.now(pytz.timezone('Asia/Kolkata')).date() - timedelta(days=RECENT_USE_DAYS)

def by_use(name, recent, total):
    """Sort key for an account from its recent and all-time transaction counts."""
    return (-int(recent or 0), -int(total or 0), (name or '').lower())

def card_usage(account_names, today=None, counted_only=False):
    """What each credit card among account_names has been used for this
    calendar month (IST): spends minus refunds, never below zero. Cards don't
    keep a balance (see apply_balance), so this is their number, and it starts
    again from zero every month. Bill payments come out of a savings account,
    so they don't touch it.

    counted_only leaves out what isn't counted in the spending analyser
    (exclude_analytics): what a card's monthly budget is measured against."""
    cards = sorted({n for n in account_names if is_cc_account(n)})
    if not cards:
        return {}
    month = (today or datetime.now(pytz.timezone('Asia/Kolkata')).date()).replace(day=1)
    signed = db.case((db.func.lower(Transaction.type) == "credit", -NATIVE_AMOUNT), else_=NATIVE_AMOUNT)
    query = (db.session.query(Transaction.account, db.func.sum(signed))
             .filter(Transaction.account.in_(cards), Transaction.month == month))
    if counted_only:
        query = query.filter(db.func.coalesce(Transaction.exclude_analytics, False) == False)  # noqa: E712
    used = dict(query.group_by(Transaction.account).all())
    return {name: max(0.0, round(float(used.get(name) or 0), 2)) for name in cards}

def _card_changes(before, budget_before):
    """Per-card used-this-month before/after for the add response (and the part
    counted toward the budget), and whether the card ended over its monthly budget."""
    if not before:
        return []
    db.session.flush()
    after = card_usage(before)
    budget_after = card_usage(before, counted_only=True)
    cards = {a.account: a for a in Account.query.filter(Account.account.in_(list(before))).all()}
    budgets = {name: card.monthly_budget for name, card in cards.items()}
    return [{
        "account": name,
        "before": before[name],
        "after": after.get(name, 0.0),
        "budget_before": budget_before.get(name, 0.0),
        "budget_after": budget_after.get(name, 0.0),
        "monthly_budget": budgets.get(name),
        "over_budget": budgets.get(name) is not None and budget_after.get(name, 0.0) > budgets[name],
        "currency": cards[name].currency or currencies.HOME,
    } for name in sorted(before) if name in budgets]

def _need_full_money():
    """Whole-ledger operations are only for users who can see the whole ledger."""
    if not current_access().full_money_edit:
        return jsonify({"success": False, "code": "FORBIDDEN", "message": "This needs edit access to all money data"}), 403
    return None
def _unknown_accounts(names):
    """A 400 when any of names isn't one of the person's own accounts, else None."""
    names = {n for n in names if n}
    own = {a for (a,) in db.session.query(Account.account).filter(Account.account.in_(names)).all()} if names else set()
    unknown = sorted(names - own)
    if unknown:
        return jsonify({"success": False, "code": "UNKNOWN_ACCOUNT",
                        "message": f"No account called {', '.join(unknown)}"}), 400
    return None
def _out_of_scope():
    return jsonify({"success": False, "code": "FORBIDDEN", "message": "That category or account is outside your access"}), 403
def get_transactions_for_sync():
    # Fetch only transactions where synced=False
    new_txs = Transaction.query.filter_by(synced=False).all()

    result = []
    for tx in new_txs:
        result.append({
            "id": tx.id,
            "date": tx.date.strftime("%Y-%m-%d"),
            "month": tx.month.strftime("%B %Y"),
            "type": tx.type.capitalize(),
            "heading": tx.heading,
            "description": tx.description or "",
            "amount": float(tx.amount),
            "account": tx.account
        })
    return result
@money_bp.route('/api/sync/check-transactions', methods=['GET'])
@require_access("money")
def check_tx_sync():
    denied = owner_only()
    if denied: return denied
    try:
        # Just count how many are waiting
        count = Transaction.query.filter_by(synced=False).count()
        return jsonify({"success": True, "count": count})
    except Exception as e:
        return jsonify({"success": False, "message": str(e)})
@money_bp.route('/api/sync/db-to-sheets', methods=['POST'])
@require_access("money")
def sync_db_to_sheets():
    denied = owner_only()
    if denied: return denied
    try:
        BATCH_SIZE = 5
        unsynced = Transaction.query.filter_by(synced=False).order_by(Transaction.date.asc(), Transaction.id.asc()).limit(BATCH_SIZE).all()
        
        if not unsynced:
            return jsonify({"success": True, "message": "No new transactions to sync to Sheets.", "synced_count": 0, "has_more": False})

        # Collect IDs and build payload BEFORE any DB changes
        tx_ids = [t.id for t in unsynced]
        payload = {
            "type": "transactions",
            "data": [
                {
                    "id": str(t.id),
                    "date": t.date.strftime("%Y-%m-%d"),
                    "month": t.month.strftime("%Y-%m-%d"),
                    "type": t.type,
                    "heading": t.heading,
                    "description": t.description,
                    "amount": float(t.amount),
                    "account": t.account
                } for t in unsynced
            ]
        }

        # ==========================================
        # OPTIMISTIC UPDATE: Mark synced FIRST, then fire to GAS.
        # Single bulk SQL UPDATE — one round-trip instead of N ORM mutations.
        # ==========================================
        Transaction.query.filter(Transaction.id.in_(tx_ids)).update(
            {Transaction.synced: True}, synchronize_session='fetch'
        )
        db.session.commit()
        print(f"✅ Marked {len(unsynced)} transactions as synced in DB")

        # Now fire the request to GAS
        sheets_msg = ""
        try:
            print(f"📡 Sending {len(unsynced)} transactions to Google Sheets...")
            response = requests.post(SHEETS_URL, json=payload, timeout=30)
            if response.status_code == 200:
                try:
                    res_data = response.json()
                    sheets_msg = res_data.get('message', 'Sheet updated')
                except ValueError:
                    sheets_msg = "Sheet updated (no JSON response)"
            else:
                sheets_msg = f"Sheet returned HTTP {response.status_code}"
        except requests.exceptions.Timeout:
            # GAS received the payload and is still processing — this is FINE.
            sheets_msg = "Sheet is processing (timed out waiting, but data was sent)"
            print(f"⏳ GAS timed out but data was sent, DB already updated")
        except requests.exceptions.ConnectionError:
            # Request never reached GAS at all — ROLLBACK
            Transaction.query.filter(Transaction.id.in_(tx_ids)).update(
                {Transaction.synced: False}, synchronize_session='fetch'
            )
            db.session.commit()
            print(f"❌ Connection error — rolled back synced status")
            return jsonify({"success": False, "message": "Could not connect to Google Sheets. Rolled back."})

        has_more = Transaction.query.filter_by(synced=False).count() > 0
        
        return jsonify({
            "success": True, 
            "message": f"Synced {len(unsynced)} transactions. {sheets_msg}",
            "synced_count": len(unsynced),
            "has_more": has_more
        })

    except Exception as e:
        print(f"❌ Sheets Sync Error: {str(e)}")
        return jsonify({"success": False, "message": str(e)})
# ---- ACCOUNTS ----
@money_bp.route('/api/accounts', methods=['GET'])
@require_access("money")
def get_accounts():
    """The accounts, most used first. Hidden (archived) ones are left out, so no
    balance or total counts them, unless ?include_archived=1 asks for them too
    (Settings, to bring one back); each says whether it's hidden."""
    access = current_access()
    # Most used first, counted in the same query, so the order costs no extra trip.
    def uses(*when):
        return (db.session.query(db.func.count(Transaction.id))
                .filter(Transaction.owner_email == Account.owner_email, Transaction.account == Account.account, *when)
                .correlate(Account).scalar_subquery())
    query = db.session.query(Account, uses(Transaction.date >= use_since()), uses())
    if request.args.get('include_archived') not in ('1', 'true'):
        query = query.filter(db.not_(Account.archived))
    rows = query.all()
    accounts = [acc for acc, _, _ in sorted(rows, key=lambda r: by_use(r[0].account, r[1], r[2]))
                if access.account_allowed(acc.account)]
    show = access.balances_visible
    used = card_usage([acc.account for acc in accounts]) if show else {}
    counted = card_usage([acc.account for acc in accounts], counted_only=True) if show else {}
    result = [
        {
            "account": acc.account,
            "balance": acc.balance if show else None,
            # What the bank itself says (by hand or from screenshots), beside the tracked balance.
            "real_balance": acc.real_balance if show else None,
            "balance_tracked": acc.balance_tracked,
            "archived": bool(acc.archived),
            "min_balance": acc.min_balance if show else None,
            # Credit cards only: spent on the card this month, the part of it the
            # budget counts (not what's left out of the spending analyser), and the budget.
            "used_this_month": used.get(acc.account),
            "budget_used_this_month": counted.get(acc.account),
            "monthly_budget": acc.monthly_budget if show else None,
            "currency": acc.currency or currencies.HOME,
            # The balance in rupees at today's rate, for totals, and the rate itself
            # (rupees per unit, unrounded, so balance x rate is balance_inr) for
            # balances that move on the phone and a card's use; null without a rate.
            "balance_inr": currencies.to_home(acc.balance or 0, acc.currency) if show else None,
            "inr_rate": currencies.known_rate(acc.currency),
        }
        for acc in accounts
    ]
    return jsonify(result)

@money_bp.route('/api/devices', methods=['POST'])
@require_access("money")
def register_device():
    """A phone's push token, so low-balance alerts reach it wherever the
    transaction was added. Only for users who may see balances."""
    access = current_access()
    token = str((request.json or {}).get('token') or '').strip()
    if not token or len(token) > 255:
        return jsonify({"success": False, "message": "Missing token"}), 400
    if not access.balances_visible:
        return jsonify({"success": True, "registered": False})
    # One atomic upsert: two registrations of the same token arriving together
    # would both miss on a read-then-insert and collide on the primary key.
    now = datetime.utcnow()
    stmt = pg_insert(DeviceToken).values(token=token, email=access.email or '', updated_at=now)
    stmt = stmt.on_conflict_do_update(
        index_elements=[DeviceToken.token],
        set_={"email": db.func.coalesce(db.func.nullif(stmt.excluded.email, ''), DeviceToken.email),
              "updated_at": now},
    )
    db.session.execute(stmt)
    db.session.commit()
    return jsonify({"success": True, "registered": True})

@money_bp.route('/api/devices/unregister', methods=['POST'])
@require_api_key
def unregister_device():
    """A phone signing out: its alerts stop until someone signs in on it again."""
    token = str((request.json or {}).get('token') or '').strip()
    if token:
        DeviceToken.query.filter_by(token=token, email=current_access().email).delete()
        db.session.commit()
    return jsonify({"success": True})

@money_bp.route('/api/accounts', methods=['PUT'])
@require_access("money")
def update_account():
    denied = _need_full_money()
    if denied: return denied
    data = request.json

    account = Account.query.filter_by(account=data['account']).first()

    if not account:
        return jsonify({"success": False, "message": "Account not found"}), 404

    if 'balance' in data:
        set_balance(account, data['balance'], 'override')
    if 'real_balance' in data:
        # What the bank says, set by hand (screenshots set it too); blank or null clears it.
        try:
            account.real_balance = _optional_amount(data['real_balance'])
        except (TypeError, ValueError):
            return jsonify({"success": False, "message": "The real balance must be a number"}), 400
    if 'archived' in data:
        # False brings back an account deleted while it had transactions.
        account.archived = bool(data['archived'])
    if 'min_balance' in data:
        # Blank or null clears the floor.
        raw = data['min_balance']
        account.min_balance = None if raw in (None, '') else float(raw)
    if 'monthly_budget' in data:
        # Blank or null clears the limit.
        if not is_cc_account(account.account):
            return jsonify({"success": False, "message": "Only credit cards have a monthly budget"}), 400
        try:
            budget = _optional_amount(data['monthly_budget'])
        except (TypeError, ValueError):
            return jsonify({"success": False, "message": "The budget must be a number"}), 400
        if budget is not None and budget <= 0:
            return jsonify({"success": False, "message": "The budget must be more than zero"}), 400
        account.monthly_budget = budget
    if 'currency' in data:
        currency = str(data['currency'] or '').strip().upper()
        if currency not in currencies.SYMBOLS:
            return jsonify({"success": False, "message": "Pick one of the listed currencies"}), 400
        # Its transactions were entered in the old one: only an account with none can switch.
        if currency != account.currency and Transaction.query.filter_by(account=account.account).first():
            return jsonify({"success": False, "message": f"{account.account} already has transactions in "
                            f"{account.currency}; add a new account for {currency}"}), 400
        account.currency = currency

    db.session.commit()

    return jsonify({'success': True})

@money_bp.route('/api/accounts', methods=['DELETE'])
@require_access("money")
def delete_account():
    """Deletes ?account=NAME. One with no transactions goes for good. One with
    history is hidden instead (archived): it leaves balances, totals and pickers,
    but its transactions, and the analytics made of them, stay as they were.
    PUT {account, archived: false} brings it back.

    Answers {deleted, archived, transactions} so the app can say which happened."""
    denied = _need_full_money()
    if denied: return denied
    name = request.args.get('account') or (request.get_json(silent=True) or {}).get('account')
    account = Account.query.filter_by(account=name).first() if name else None
    if not account:
        return jsonify({"success": False, "message": "Account not found"}), 404

    used = Transaction.query.filter_by(account=account.account).count()
    if used:
        account.archived = True
        db.session.commit()
        return jsonify({"success": True, "deleted": False, "archived": True, "transactions": used})

    # Hand-set balance jumps only matter to its transactions' running balances.
    BalanceAdjustment.query.filter_by(account=account.account).delete()
    db.session.delete(account)
    db.session.commit()
    return jsonify({"success": True, "deleted": True, "archived": False, "transactions": 0})

ACCOUNT_KINDS = ("savings", "credit_card")
MAX_ACCOUNT_NAME = 50

def _account_dict(acc):
    return {
        "account": acc.account,
        "balance": acc.balance,
        "real_balance": acc.real_balance,
        "balance_tracked": acc.balance_tracked,
        "archived": bool(acc.archived),
        "min_balance": acc.min_balance,
        "used_this_month": 0.0 if is_cc_account(acc.account) else None,
        "budget_used_this_month": 0.0 if is_cc_account(acc.account) else None,
        "monthly_budget": acc.monthly_budget,
        "currency": acc.currency or currencies.HOME,
        "balance_inr": currencies.to_home(acc.balance or 0, acc.currency),
        "inr_rate": currencies.known_rate(acc.currency),
    }

def _optional_amount(raw):
    """A money amount from the request: None when blank, a float otherwise. Raises ValueError."""
    if raw in (None, ''):
        return None
    value = round(float(raw), 2)
    if value != value or value in (float('inf'), float('-inf')):
        raise ValueError("not a number")
    return value

@money_bp.route('/api/accounts', methods=['POST'])
@require_access("money")
def create_account():
    """Adds an account: {name, type, balance?, min_balance?}.

    A savings account tracks its balance (starting from `balance`) and may keep a
    floor. A credit card is named CC-... like the others, which is what marks it
    as one everywhere. It's listed alongside them (tracked, like the existing
    cards) at ₹0, which transactions never move (see apply_balance), so it
    doesn't change any totals."""
    denied = _need_full_money()
    if denied: return denied
    data = request.json or {}

    def bad(message, status=400):
        return jsonify({"success": False, "message": message}), status

    kind = data.get("type")
    if kind not in ACCOUNT_KINDS:
        return bad("Pick a savings account or a credit card")
    name = " ".join(str(data.get("name") or "").split())
    if kind == "credit_card":
        bare = re.sub(r"^CC[\s\-]*", "", name, flags=re.IGNORECASE).strip()
        if not bare:
            return bad("Give the card a name")
        name = f"CC-{bare}"
    else:
        if not name:
            return bad("Give the account a name")
        if is_cc_account(name):
            return bad("Names starting with CC are for credit cards")
    if len(name) > MAX_ACCOUNT_NAME:
        return bad(f"Keep the name under {MAX_ACCOUNT_NAME} characters")

    taken = Account.query.filter(db.func.lower(Account.account) == name.lower()).first()
    if taken and taken.archived:
        return bad(f"{taken.account} was deleted but still has transactions; "
                   f"bring it back from the deleted accounts in Settings", 409)
    if taken:
        return bad(f"There's already an account called {taken.account}", 409)

    try:
        balance = _optional_amount(data.get("balance")) or 0.0
        min_balance = _optional_amount(data.get("min_balance"))
        monthly_budget = _optional_amount(data.get("monthly_budget"))
    except (TypeError, ValueError):
        return bad("Amounts must be numbers")
    if min_balance is not None and min_balance < 0:
        return bad("The minimum balance can't be negative")
    if monthly_budget is not None and monthly_budget <= 0:
        return bad("The budget must be more than zero")
    currency = str(data.get("currency") or currencies.HOME).strip().upper()
    if currency not in currencies.SYMBOLS:
        return bad("Pick one of the listed currencies")

    savings = kind == "savings"
    account = Account(
        account=name,
        balance=balance if savings else 0,
        real_balance=None,
        balance_tracked=True,
        min_balance=min_balance if savings else None,
        monthly_budget=None if savings else monthly_budget,
        currency=currency,
    )
    db.session.add(account)
    db.session.commit()
    return jsonify({"success": True, "account": _account_dict(account)})

@money_bp.route('/api/transactions/categories', methods=['GET'])
@require_access("money")
def get_categories():
    try:
        # SQL DISTINCT is O(1) payload size and extremely fast on the DB level
        cats = current_access().scope_transactions(db.session.query(Transaction.heading)).distinct().all()
        return jsonify({"success": True, "categories": sorted([c[0] for c in cats if c[0]])})
    except Exception as e:
        return jsonify({"success": False, "message": str(e)})
# ---- BUDGETS ----
def excluded_headings(headings=None):
    """Categories switched off for the spending analyser: every transaction in
    them is exclude_analytics (the category toggle sets them all). Optionally
    only among headings."""
    flag = db.func.coalesce(Transaction.exclude_analytics, False)
    query = db.session.query(Transaction.heading)
    if headings is not None:
        query = query.filter(Transaction.heading.in_(headings))
    return {h for (h,) in query.group_by(Transaction.heading)
            .having(db.func.count() == db.func.sum(db.case((flag, 1), else_=0))).all()}

@money_bp.route('/api/budgets', methods=['GET'])
@require_access("money")
def get_budgets():
    try:
        access = current_access()
        # A category left out of the spending analyser is left out of budgets too;
        # its budget is kept, and comes back if the category is counted again.
        hidden = excluded_headings()
        budgets = [b for b in Budget.query.all() if access.category_allowed(b.category) and b.category not in hidden]
        result = [{"category": b.category, "monthly_limit": b.monthly_limit} for b in budgets]
        return jsonify({"success": True, "budgets": result})
    except Exception as e:
        return jsonify({"success": False, "message": str(e)})

@money_bp.route('/api/budgets', methods=['PUT'])
@require_access("money")
def update_budget():
    data = request.json
    category = data.get('category')
    monthly_limit = data.get('monthly_limit')
    
    if not category:
        return jsonify({"success": False, "message": "Category is required"}), 400
    if not current_access().category_allowed(category):
        return _out_of_scope()

    try:
        budget = Budget.query.filter_by(category=category).first()
        if monthly_limit is None or float(monthly_limit) <= 0:
            if budget:
                db.session.delete(budget)
        else:
            if budget:
                budget.monthly_limit = float(monthly_limit)
            else:
                new_budget = Budget(category=category, monthly_limit=float(monthly_limit))
                db.session.add(new_budget)
        db.session.commit()
        return jsonify({"success": True})
    except Exception as e:
        db.session.rollback()
        return jsonify({"success": False, "message": str(e)})

@money_bp.route('/api/budgets/bulk', methods=['PUT'])
@require_access("money")
def update_budgets_bulk():
    data = request.json
    if not isinstance(data, list):
        return jsonify({"success": False, "message": "Expected an array of budgets"}), 400
    if any(item.get('category') and not current_access().category_allowed(item.get('category')) for item in data):
        return _out_of_scope()
        
    try:
        for item in data:
            category = item.get('category')
            monthly_limit = item.get('monthly_limit')
            if not category:
                continue
                
            budget = Budget.query.filter_by(category=category).first()
            if monthly_limit is None or float(monthly_limit) <= 0:
                if budget:
                    db.session.delete(budget)
            else:
                if budget:
                    budget.monthly_limit = float(monthly_limit)
                else:
                    new_budget = Budget(category=category, monthly_limit=float(monthly_limit))
                    db.session.add(new_budget)
        db.session.commit()
        return jsonify({"success": True})
    except Exception as e:
        db.session.rollback()
        return jsonify({"success": False, "message": str(e)})

@money_bp.route('/api/budgets/suggestions', methods=['GET'])
@require_access("money")
def get_budget_suggestions():
    """Suggest a monthly budget per category from spending history.

    Uses an exponentially-weighted average over completed months (the
    in-progress month is excluded so it can't drag the average down), so
    recent months count more than older ones. Categories need at least 2
    completed months of spend before a suggestion is confident enough to
    surface. "Debit" only, excluding exclude_analytics — same definition
    of "spent" the budget progress bars already use, so the numbers line
    up with what the user sees on screen.
    """
    try:
        rows = (
            current_access().scope_transactions(db.session.query(Transaction.heading, Transaction.month, Transaction.amount))
            .filter(Transaction.type == 'Debit')
            .filter(db.or_(Transaction.exclude_analytics == False, Transaction.exclude_analytics.is_(None)))
            .all()
        )
        if not rows:
            return jsonify({"success": True, "suggestions": {}})

        df = pd.DataFrame(rows, columns=["heading", "month", "amount"])
        df["month"] = pd.to_datetime(df["month"])

        # The server runs on UTC; the month in progress is India's.
        current_month_start = pd.Timestamp(datetime.now(pytz.timezone('Asia/Kolkata')).date().replace(day=1))
        df = df[df["month"] < current_month_start]  # drop the partial in-progress month
        if df.empty:
            return jsonify({"success": True, "suggestions": {}})

        monthly = df.groupby(["heading", "month"], as_index=False)["amount"].sum()

        suggestions = {}
        for heading, g in monthly.groupby("heading"):
            g = g.sort_values("month")
            if len(g) < 2:
                continue  # not enough history for a confident suggestion
            ewma = g["amount"].ewm(span=3, adjust=False).mean().iloc[-1]
            suggestions[heading] = {
                "suggested": round(float(ewma), 2),
                "months_of_history": int(len(g)),
            }

        return jsonify({"success": True, "suggestions": suggestions})
    except Exception as e:
        return jsonify({"success": False, "message": str(e)})
# ---- TRANSACTIONS ----
@money_bp.route('/api/transactions', methods=['GET'])
@require_access("money")
def get_transactions():
    # Pagination and filtering parameters
    limit = request.args.get('limit', 100, type=int)
    offset = request.args.get('offset', 0, type=int)
    month_filter = request.args.get('month')  # Format: YYYY-MM
    year_filter = request.args.get('year', type=int)
    
    # Limit max results to prevent abuse
    limit = min(limit, 500)
    
    # Sort by date first, then by the timestamp ID (newest added at the top)
    query = current_access().scope_transactions(Transaction.query).order_by(Transaction.date.desc(), Transaction.id.desc())
    
    # Apply month filter if provided
    if month_filter:
        try:
            month_obj = datetime.strptime(month_filter, '%Y-%m')
            month_obj = month_obj.replace(day=1)
            query = query.filter(Transaction.month == month_obj)
        except:
            pass
    
    # Total count before pagination (for frontend to know if more data exists)
    total_count = query.count()
    
    transactions = query.limit(limit).offset(offset).all()
    
    # Fetch splits for this page of transactions
    tx_ids = [tx.id for tx in transactions]
    splits = Split.query.filter(Split.transaction_id.in_(tx_ids)).all()
    split_map = {s.transaction_id: {"id": s.id, "total_amount": s.total_amount, "members": s.members} for s in splits}

    result = [
        {
            "id": tx.id,
            "account": tx.account,
            "date": tx.date.strftime("%Y-%m-%d"),
            "month": tx.month.strftime("%Y-%m-%d"),
            "type": tx.type,
            "heading": tx.heading,
            "description": tx.description,
            "amount": tx.amount,
            "original_amount": tx.original_amount,
            "currency": tx.currency,
            "exclude_analytics": getattr(tx, 'exclude_analytics', False),
            "split": split_map.get(tx.id)
        }
        for tx in transactions
    ]

    # ?with_balances=1: each row's account balance right after it (the app's list).
    if request.args.get('with_balances') in ('1', 'true') and current_access().balances_visible:
        from blueprints.money_query import balances_after  # money_query imports this module
        after = balances_after(transactions)
        for row in result:
            row["balance_after"] = after.get(row["id"])

    return jsonify({
        "transactions": result,
        "total": total_count,
        "limit": limit,
        "offset": offset,
        "hasMore": (offset + limit) < total_count
    })

@money_bp.route('/api/transactions', methods=['POST'])
@require_access("money")
def add_transaction():
    try:
        data = request.json
        transactions_data = data if isinstance(data, list) else [data]
        added_count = 0
        access = current_access()
        if any(not access.tx_allowed(item.get('heading'), item.get('account')) for item in transactions_data):
            return _out_of_scope()
        invalid = _invalid_types(transactions_data) or _unknown_accounts(item.get('account') for item in transactions_data)
        if invalid: return invalid
        # Cinema entries also write to SabDekho, so only link them for users who may.
        can_link_movies = access.can("sabdekho", "edit")

        # If every existing transaction in a category is excluded from analytics,
        # new ones in that category are excluded too.
        auto_excluded = excluded_headings({item.get('heading') for item in transactions_data})
        
        # --- NEW: Perform a preemptive RSS sync if any transaction is a Cinema transaction
        # so that recent Letterboxd logs are in the DB before we append tags to them.
        has_cinema = any(item.get('heading', '').strip().lower() == 'cinema' for item in transactions_data)
        lbx_username = letterboxd_username() if can_link_movies and has_cinema else None
        if lbx_username:
            try:
                # Silently consume the generator to execute the sync in fast mode
                for _ in _perform_rss_sync_generator(lbx_username, fast_mode=True):
                    pass
            except Exception as e:
                print(f"Failed background RSS sync: {e}")

        touched_accounts = {item['account'] for item in transactions_data}
        balances_before = _balance_snapshot(touched_accounts) if access.balances_visible else {}
        cards_before = card_usage(touched_accounts) if access.balances_visible else {}
        cards_budget_before = card_usage(touched_accounts, counted_only=True) if access.balances_visible else {}
        tx_ids = new_transaction_ids(len(transactions_data))
        movie_link_errors = []
        movie_link_successes = []

        for item in transactions_data:
            date_obj = datetime.strptime(item['date'], '%Y-%m-%d')
            month_obj = date_obj.replace(day=1)
            
            amount = float(item['amount'])
            tx_type = normalize_tx_type(item['type'])
            acc_name = item['account']
            
            new_tx = Transaction(
                id=tx_ids[added_count],
                account=acc_name,
                date=date_obj,
                month=month_obj,
                type=tx_type,
                heading=item['heading'],
                description=item.get('description', ''),
                exclude_analytics=bool(item.get('exclude_analytics')) or item.get('heading') in auto_excluded,
                **priced(acc_name, amount)
            )
            db.session.add(new_tx)
            db.session.flush() # Force insert of transaction to satisfy foreign key constraints
            
            if item.get('split'):
                split_data = item['split']
                new_split = Split(
                    transaction_id=new_tx.id,
                    total_amount=split_data['total_amount'],
                    members=split_data['members']
                )
                db.session.add(new_split)
            
            apply_balance(acc_name, tx_type, amount)

            # --- Link the film: a picked movie is enough, tags are optional ---
            if can_link_movies and item.get('heading', '').strip().lower() == 'cinema' and (item.get('movie_data') or item.get('movie_tags')):
                movie_data = item.get('movie_data')
                
                if movie_data and movie_data.get('tmdb_id'):
                    tmdb_id = movie_data['tmdb_id']
                    movie_title = movie_data['title']
                    
                    movie = Movie.query.filter_by(tmdb_id=tmdb_id).first()
                    if not movie:
                        # Fetched per movie: a year left over from an earlier row
                        # in this batch must never leak onto this one.
                        details = fetch_tmdb_movie_details(tmdb_id)
                        movie = Movie(
                            tmdb_id=tmdb_id,
                            name=movie_title,
                            poster_path=movie_data.get('poster_path'),
                            status='WATCHED',
                            runtime=details["runtime"],
                            release_year=details["release_year"],
                            release_date=details["release_date"],
                            director=details["director"],
                            top_cast=details["top_cast"],
                            language=details["language"],
                        )
                        db.session.add(movie)
                        db.session.flush()
                    elif not movie.language:
                        # Added before this path saved it: fill it in now.
                        movie.language = fetch_tmdb_movie_details(tmdb_id)["language"]
                        
                    # Ensure we have a diary log
                    log_date = date_obj.date()
                    existing_log = MovieDiaryLog.query.filter_by(movie_id=movie.id, date=log_date).first()
                    
                    # Add automatic tags
                    # Tag by the year of the visit itself, so a backdated entry
                    # from last December doesn't land in this year's theatre stats.
                    current_year = log_date.year
                    auto_tags = ["overall-theatres", f"theatres-{current_year}"]
                    
                    # Convert incoming comma string or array to array
                    inc_tags = item.get('movie_tags')
                    if isinstance(inc_tags, str):
                        new_tags = [t.strip() for t in inc_tags.split(',') if t.strip()]
                    elif isinstance(inc_tags, list):
                        new_tags = [t.strip() for t in inc_tags if t.strip()]
                    else:
                        new_tags = []
                        
                    all_new_tags = auto_tags + new_tags
                    
                    if not existing_log:
                        existing_log = MovieDiaryLog(
                            movie_id=movie.id,
                            date=log_date,
                            tags=", ".join(all_new_tags)
                        )
                        db.session.add(existing_log)
                    else:
                        if existing_log.tags:
                            existing_tags = [t.strip() for t in existing_log.tags.split(',') if t.strip()]
                            combined = list(set(existing_tags + all_new_tags))
                            existing_log.tags = ", ".join(combined)
                        else:
                            existing_log.tags = ", ".join(all_new_tags)
                            
                    movie_link_successes.append(movie_title)
                else:
                    movie_link_errors.append(f"Movie selection missing for Cinema transaction.")

            added_count += 1
            
        balance_changes = _balance_changes(balances_before)
        card_changes = _card_changes(cards_before, cards_budget_before)
        db.session.commit()
        invalidate_stats_cache()
        send_low_balance_alert(balance_changes, data_owner())
        send_card_budget_alert(card_changes, data_owner())
        
        msg = f"Successfully added {added_count} transactions & updated balances!"
        if movie_link_successes:
            msg += f"\n\n🍿 Logged in SabDekho as theatre trips: {', '.join(movie_link_successes)}"
        if movie_link_errors:
            msg += f"\n\n⚠️ Warning: {', '.join(movie_link_errors)}"
            
        # Cards go in their own list: older apps read every "balances" entry as money left.
        return jsonify({"success": True, "message": msg, "balances": balance_changes, "cards": card_changes})

    except currencies.RateUnavailable as e:
        db.session.rollback()
        return jsonify({"success": False, "code": "NO_RATE",
                        "message": f"{e}. Nothing was saved; try again in a bit."}), 503
    except Exception as e:
        print(f"❌ Error adding transaction(s): {str(e)}")
        db.session.rollback() # Safely undo everything if there's an error
        return jsonify({"success": False, "message": str(e)}), 500
@money_bp.route('/api/sync/ocr-split', methods=['POST'])
@require_access("money")
def sync_ocr_split():
    denied = owner_only()
    if denied: return denied
    try:
        # No link required anymore, API.gs will fetch the latest image from the folder
        payload = {"type": "ocr_split"}
        response = requests.post(SHEETS_URL, json=payload, timeout=60)
        res_data = response.json()
        
        if res_data.get('status') == 'success':
            raw_text = res_data.get('text', '')
            print("=== RAW OCR TEXT ===")
            print(raw_text)
            print("====================")
            total_amount = 0
            members = []
            lines = [l.strip() for l in raw_text.split('\n') if l.strip()]
            
            members = []
            current_member = None
            total_amount = 0

            for line in lines:
                lower_line = line.lower()
                
                # 1. Total
                if lower_line.startswith('total:'):
                    amt_match = re.search(r'([\d,]+(?:\.\d{1,2})?)\s*$', line)
                    if amt_match:
                        total_amount = max(total_amount, float(amt_match.group(1).replace(',', '')))
                    continue
                    
                # 2. Check if amount
                amt_match = re.search(r'^(?:€|₹|rs\.?|inr|r)?\s*([\d,]+(?:\.\d{1,2})?)$', lower_line, re.IGNORECASE)
                if amt_match:
                    if current_member and current_member.get('amount') is None:
                        current_member['amount'] = float(amt_match.group(1).replace(',', ''))
                    continue
                    
                # 3. Check if status
                if lower_line in ['paid', 'unpaid', 'sent this request']:
                    if current_member:
                        current_member['paid'] = (lower_line == 'paid' or lower_line == 'sent this request')
                    continue
                    
                # 4. Check noise
                if len(line) <= 1 or ' paid' in lower_line or 'left' in lower_line or 'send reminder' in lower_line or lower_line in ['popcorn', 'split with', 'paid by', 'google pay']:
                    continue
                    
                # 5. Must be a name!
                if current_member:
                    members.append(current_member)
                current_member = {'name': line, 'amount': None, 'paid': False}
                
            if current_member:
                members.append(current_member)
                
            # Filter out invalid members (e.g. no amount detected)
            members = [m for m in members if m['amount'] is not None]
            
            return jsonify({"success": True, "total_amount": total_amount, "members": members, "raw_text": raw_text})
        else:
            return jsonify({"success": False, "message": res_data.get('message', 'Unknown error')})
            
    except Exception as e:
        return jsonify({"success": False, "message": str(e)}), 500
@money_bp.route('/api/splits', methods=['POST'])
@require_access("money")
def save_split():
    try:
        data = request.json
        transaction_id = data.get('transaction_id')
        total_amount = data.get('total_amount')
        members = data.get('members', [])
        new_tx_amount = data.get('transaction_amount')
        
        if not transaction_id or total_amount is None:
            return jsonify({"success": False, "message": "transaction_id and total_amount required"}), 400
        scoped_tx = Transaction.query.get(transaction_id)
        if not scoped_tx:
            return jsonify({"success": False, "message": "Transaction not found"}), 404
        if not current_access().tx_allowed(scoped_tx.heading, scoped_tx.account):
            return _out_of_scope()
            
        split = Split.query.filter_by(transaction_id=transaction_id).first()
        if split:
            split.total_amount = total_amount
            split.members = members
        else:
            split = Split(transaction_id=transaction_id, total_amount=total_amount, members=members)
            db.session.add(split)
            
        # Load the transaction to mark it as unsynced
        tx = Transaction.query.get(transaction_id)
        if tx:
            if new_tx_amount is not None and native_amount(tx) != float(new_tx_amount):
                apply_balance(tx.account, tx.type, native_amount(tx), undo=True)
                _set_amount(tx, float(new_tx_amount))
                apply_balance(tx.account, tx.type, native_amount(tx))

            # Always mark as unsynced so it gets pushed to Sheets
            tx.synced = False
            
        db.session.commit()
        return jsonify({"success": True, "split": {"id": split.id, "total_amount": split.total_amount, "members": split.members}})
    except Exception as e:
        db.session.rollback()
        return jsonify({"success": False, "message": str(e)}), 500
@money_bp.route('/api/splits/<int:transaction_id>', methods=['DELETE'])
@require_access("money")
def delete_split(transaction_id):
    tx = Transaction.query.get(transaction_id)
    if tx and not current_access().tx_allowed(tx.heading, tx.account):
        return _out_of_scope()
    try:
        Split.query.filter_by(transaction_id=transaction_id).delete()
        db.session.commit()
        return jsonify({"success": True})
    except Exception as e:
        db.session.rollback()
        return jsonify({"success": False, "message": str(e)}), 500
@money_bp.route('/api/sync/ocr-balances', methods=['POST'])
@require_access("money")
def sync_ocr_balances():
    denied = owner_only()
    if denied: return denied
    try:
        # Trigger GAS to process images
        payload = {"type": "trigger_ocr"}
        # High timeout (120s) because OCR processing on Drive takes time
        response = requests.post(SHEETS_URL, json=payload, timeout=120)
        res_data = response.json()

        if res_data.get('status') == 'no_images':
            return jsonify({"success": True, "message": res_data.get('message')})

        # All banks or none: a screenshot that missed some changes nothing and stays for another try.
        unread = [b for b in (res_data.get('unread') or []) if isinstance(b, str)]
        if res_data.get('status') == 'incomplete' or (res_data.get('status') == 'success' and unread):
            missed = ', '.join(unread) or "some banks"
            return jsonify({"success": False,
                            "message": f"Couldn't read {missed}, so nothing was changed. Try again with a new screenshot."})

        if res_data.get('status') == 'success':
            parsed_balances = res_data.get('data', {})
            updated_count = 0

            for bank, amount in parsed_balances.items():
                if amount != "":
                    acc = Account.query.filter_by(account=bank).first()
                    if acc:
                        acc.real_balance = float(amount)
                        updated_count += 1

            db.session.commit()
            return jsonify({"success": True, "message": f"✅ Processed screenshots and updated {updated_count} real balances!"})
        else:
            return jsonify({"success": False, "message": "Failed to process OCR via Sheets."})

    except Exception as e:
        return jsonify({"success": False, "message": str(e)})
@money_bp.route('/api/transactions/<int:tid>', methods=['DELETE'])
@require_access("money")
def delete_transaction(tid):
    tx = Transaction.query.filter_by(id=tid).first()

    if not tx or not current_access().tx_allowed(tx.heading, tx.account):
        return jsonify({"success": False, "message": "Transaction not found"}), 404

    apply_balance(tx.account, tx.type, native_amount(tx), undo=True)

    # Matches block 2 of the Apps Script; sent once the delete is committed.
    sheets_payload = {"type": "delete_transaction", "data": {"id": str(tx.id), "account": tx.account}}

    # Delete associated split if it exists
    Split.query.filter_by(transaction_id=tx.id).delete()

    db.session.delete(tx)
    db.session.commit()
    post_to_sheets_later(sheets_payload)

    return jsonify({"success": True})
@money_bp.route('/api/transactions/<int:tid>', methods=['PUT'])
@require_access("money")
def edit_transaction(tid):
    try:
        data = request.json
        tx = Transaction.query.filter_by(id=tid).first()
        access = current_access()

        if not tx or not access.tx_allowed(tx.heading, tx.account):
            return jsonify({"success": False, "message": "Transaction not found"}), 404
        if not access.tx_allowed(data['heading'], data['account']):
            return _out_of_scope()
        invalid = _invalid_types([data]) or _unknown_accounts([data.get('account')])
        if invalid: return invalid
        new_type = normalize_tx_type(data['type'])

        apply_balance(tx.account, tx.type, native_amount(tx), undo=True)

        # Check if actual financial data changed before triggering a sync
        date_str = data['date']
        if 'T' in date_str:
            date_str = date_str.split('T')[0]
        date_obj = datetime.strptime(date_str, '%Y-%m-%d')

        entered = _entered_amount(tx, data)
        needs_sync = (
            str(tx.date) != date_str or
            tx.type != new_type or
            tx.heading != data['heading'] or
            (tx.description or '') != data.get('description', '') or
            float(native_amount(tx)) != entered or
            tx.account != data['account']
        )

        tx.date = date_obj
        tx.month = date_obj.replace(day=1)
        tx.type = new_type
        tx.heading = data['heading']
        tx.description = data.get('description', '')
        tx.account = data['account']
        _set_amount(tx, entered)
        tx.exclude_analytics = data.get('exclude_analytics', False)
        
        # Mark as unsynced ONLY if core fields changed (ignore exclude toggle)
        if needs_sync:
            tx.synced = False

        apply_balance(tx.account, tx.type, native_amount(tx))

        db.session.commit()
        return jsonify({"success": True, "message": "Transaction updated successfully!"})

    except Exception as e:
        print(f"❌ Error updating transaction: {str(e)}")
        db.session.rollback() # Safely undo if something breaks
        return jsonify({"success": False, "message": str(e)})
@money_bp.route('/api/transactions/bulk-edit', methods=['PUT', 'OPTIONS'])
@require_access("money")
def bulk_edit_transactions():
    try:
        updates = request.json  # Expecting a list of transaction dictionaries
        if not isinstance(updates, list):
            return jsonify({"success": False, "message": "Invalid payload format."}), 400

        updated_count = 0
        access = current_access()
        by_id = {t.id: t for t in Transaction.query.filter(Transaction.id.in_([u.get('id') for u in updates])).all()}
        for data in updates:
            old = by_id.get(data.get('id'))
            if (old and not access.tx_allowed(old.heading, old.account)) or not access.tx_allowed(data.get('heading'), data.get('account')):
                return _out_of_scope()
        invalid = _invalid_types(updates) or _unknown_accounts(u.get('account') for u in updates)
        if invalid: return invalid

        for data in updates:
            tx_id = data.get('id')
            tx = Transaction.query.filter_by(id=tx_id).first()

            if not tx:
                continue  # Skip if ID not found somehow

            new_type = normalize_tx_type(data['type'])
            apply_balance(tx.account, tx.type, native_amount(tx), undo=True)

            date_str = data['date']
            if 'T' in date_str:
                date_str = date_str.split('T')[0]
                
            date_obj = datetime.strptime(date_str, '%Y-%m-%d')

            entered = _entered_amount(tx, data)
            needs_sync = (
                str(tx.date) != date_str or
                tx.type != new_type or
                tx.heading != data['heading'] or
                (tx.description or '') != data.get('description', '') or
                float(native_amount(tx)) != entered or
                tx.account != data['account']
            )

            tx.date = date_obj
            tx.month = date_obj.replace(day=1)
            tx.type = new_type
            tx.heading = data['heading']
            tx.description = data.get('description', '')
            tx.account = data['account']
            _set_amount(tx, entered)
            tx.exclude_analytics = data.get('exclude_analytics', False)
            
            # Mark as unsynced ONLY if core fields changed
            if needs_sync:
                tx.synced = False

            apply_balance(tx.account, tx.type, native_amount(tx))

            updated_count += 1

        db.session.commit()
        return jsonify({"success": True, "message": f"Successfully updated {updated_count} transactions!"})

    except Exception as e:
        print(f"❌ Error in bulk edit: {str(e)}")
        db.session.rollback() # Safely undo everything if one breaks
        return jsonify({"success": False, "message": str(e)})
@money_bp.route('/api/transactions/bulk-delete', methods=['POST', 'OPTIONS'])
@require_access("money")
def bulk_delete_transactions():
    if request.method == 'OPTIONS':
        return '', 200
    try:
        ids = request.json
        if not isinstance(ids, list):
            return jsonify({"success": False, "message": "Invalid payload format."}), 400

        deleted_data = []
        access = current_access()
        if any(not access.tx_allowed(t.heading, t.account) for t in Transaction.query.filter(Transaction.id.in_(ids)).all()):
            return _out_of_scope()

        # One query for all of them (was one per id).
        for tx in Transaction.query.filter(Transaction.id.in_(ids)).all():

            apply_balance(tx.account, tx.type, native_amount(tx), undo=True)

            # Delete split first if it exists
            Split.query.filter_by(transaction_id=tx.id).delete()

            # Track it and delete from DB
            deleted_data.append({"id": str(tx.id), "account": tx.account})
            db.session.delete(tx)

        db.session.commit()
        # One bulk webhook to Google Sheets, after the commit and off the request.
        if deleted_data:
            post_to_sheets_later({"type": "bulk_delete_transactions", "data": deleted_data})
        return jsonify({"success": True, "message": f"Successfully deleted {len(deleted_data)} transactions!"})

    except Exception as e:
        db.session.rollback()
        return jsonify({"success": False, "message": str(e)})
@money_bp.route('/api/transactions/category/exclude', methods=['PUT', 'OPTIONS'])
@require_access("money")
def category_exclude():
    if request.method == 'OPTIONS':
        return '', 200
    try:
        data = request.json
        heading = data.get('heading')
        exclude = data.get('exclude', False)

        if not heading:
            return jsonify({"success": False, "message": "Heading is required"}), 400
        if not current_access().category_allowed(heading):
            return _out_of_scope()

        # Find all transactions with this category and flip their flag
        txs = current_access().scope_transactions(Transaction.query.filter_by(heading=heading)).all()
        updated_count = 0
        for tx in txs:
            if getattr(tx, 'exclude_analytics', False) != exclude:
                tx.exclude_analytics = exclude
                # We do NOT set tx.synced = False here since this doesn't affect Sheets
                updated_count += 1

        db.session.commit()
        return jsonify({"success": True, "message": f"Updated {updated_count} transactions"})

    except Exception as e:
        db.session.rollback()
        return jsonify({"success": False, "message": str(e)})
