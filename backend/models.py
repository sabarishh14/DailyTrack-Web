"""SQLAlchemy models, shared by all blueprints."""
from datetime import datetime, date
from extensions import db
from tenancy import stamp_owner, install_owner_filter

# Rupees stored exactly to the paisa. Python still sees floats, so JSON stays numeric.
Money = db.Numeric(14, 2, asdecimal=False)
# BIGINT (BIGSERIAL when the database numbers it) on Postgres; SQLite (the API
# tests) only auto-numbers INTEGER keys.
BigId = db.BigInteger().with_variant(db.Integer, "sqlite")


class Owned:
    """Belongs to one person. Queries only ever see the signed-in person's rows,
    and new rows are stamped with them (tenancy.py)."""
    owner_email = db.Column(db.String(120), nullable=False, index=True, default=stamp_owner)


class Account(Owned, db.Model):
    __tablename__ = "accounts"
    # Names are per person: two people can both have a KOTAK.
    __table_args__ = (db.PrimaryKeyConstraint("owner_email", "account"),)
    account = db.Column(db.String(50), nullable=False)
    balance = db.Column(Money, default=0)
    real_balance = db.Column(Money, nullable=True)
    balance_tracked = db.Column(db.Boolean, default=True)
    # Warn when a transaction would take the balance below this. None = no floor.
    min_balance = db.Column(Money, nullable=True)
    # A credit card's spending limit for each calendar month. None = no limit.
    monthly_budget = db.Column(Money, nullable=True)
    # ISO code the account holds money in; its balance, minimum and budget are in it (currencies.py).
    currency = db.Column(db.String(3), nullable=False, default="INR", server_default="INR")
    # Deleted while it still had transactions: out of balances, totals and pickers,
    # but its history stays. Brought back with PUT /api/accounts {archived: false}.
    archived = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
class Transaction(Owned, db.Model):
    __tablename__ = "transactions"
    # Identical spends on one day are fine (two ₹90 snacks), so there's no
    # uniqueness rule beyond the id.
    __table_args__ = (
        db.ForeignKeyConstraint(['owner_email', 'account'], ['accounts.owner_email', 'accounts.account'],
                                name='fk_transactions_account'),
    )
    id = db.Column(BigId, primary_key=True)
    account = db.Column(db.String(50))
    date = db.Column(db.Date, nullable=False, index=True) # <-- Added index for faster sorting
    month = db.Column(db.Date, nullable=False, index=True) # <-- Added index for faster filtering
    type = db.Column(db.String(10), nullable=False)
    heading = db.Column(db.String(100), nullable=False)
    description = db.Column(db.String(255))
    amount = db.Column(Money, nullable=False)
    synced = db.Column(db.Boolean, default=False)
    exclude_analytics = db.Column(db.Boolean, default=False)
    # On an account in another currency: `amount` is in rupees, and these keep
    # what was entered and the rupees per unit it was stored at. Null on rupee accounts.
    original_amount = db.Column(Money, nullable=True)
    currency = db.Column(db.String(3), nullable=True)
    fx_rate = db.Column(db.Float, nullable=True)
class Split(Owned, db.Model):
    __tablename__ = "splits"
    id = db.Column(BigId, primary_key=True)
    transaction_id = db.Column(db.BigInteger, db.ForeignKey('transactions.id'), unique=True, nullable=False)
    total_amount = db.Column(Money, nullable=False)
    members = db.Column(db.JSON, nullable=False, default=list)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
class RecurringTask(Owned, db.Model):
    __tablename__ = "recurring_tasks"
    id = db.Column(BigId, primary_key=True)
    asset_name = db.Column(db.String(100)) # e.g., 'EPF'
    amount_to_add = db.Column(db.Float)    # e.g., 2210
    interval_value = db.Column(db.Integer, default=1)
    interval_unit = db.Column(db.String(10), default='months') # 'days', 'months', 'years'
    next_run_date = db.Column(db.Date)
    is_active = db.Column(db.Boolean, default=True)
class EquityHolding(Owned, db.Model):
    __tablename__ = "equity_holdings"

    id = db.Column(BigId, primary_key=True)
    date = db.Column(db.Date, nullable=False, index=True)
    symbol = db.Column(db.String(100), nullable=False)
    quantity = db.Column(db.Float, nullable=False)
    average_price = db.Column(db.Float, nullable=False)
    ltp = db.Column(db.Float, nullable=False)
    invested_value = db.Column(db.Float, nullable=False)
    current_value = db.Column(db.Float, nullable=False)
    # A day without a sync: the last sync's holdings at that day's prices (kite_daily.py).
    repriced = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
class PhysicalActivity(Owned, db.Model):
    __tablename__ = "physical_activity"
    __table_args__ = (db.UniqueConstraint("owner_email", "date", name="uq_physical_activity_owner_date"),)

    id = db.Column(BigId, primary_key=True)
    date = db.Column(db.Date, nullable=False)
    gym = db.Column(db.Boolean, default=False)
    badminton = db.Column(db.Boolean, default=False)
    table_tennis = db.Column(db.Boolean, default=False)
    cricket = db.Column(db.Boolean, default=False)
    others = db.Column(db.Boolean, default=False)
    description = db.Column(db.String(255))
class MutualFundHolding(Owned, db.Model):
    __tablename__ = "mf_holdings"

    id = db.Column(BigId, primary_key=True)
    date = db.Column(db.Date, nullable=False, index=True)
    symbol = db.Column(db.String(100), nullable=False)
    quantity = db.Column(db.Float, nullable=False)
    average_price = db.Column(db.Float, nullable=False)
    nav = db.Column(db.Float, nullable=False)
    invested_value = db.Column(db.Float, nullable=False)
    current_value = db.Column(db.Float, nullable=False)
    isin = db.Column(db.String(12))    # Kite's tradingsymbol; missing on syncs before it was kept
    repriced = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
class ManualAsset(Owned, db.Model):
    __tablename__ = "manual_assets"

    id = db.Column(BigId, primary_key=True)
    category = db.Column(db.String(50), nullable=False) # FD, EPF, PPF, NPS, SGB, RSU, RealEstate, Cash
    name = db.Column(db.String(100), nullable=False)
    invested_value = db.Column(db.Float, default=0.0)
    current_value = db.Column(db.Float, default=0.0)
    interest_rate = db.Column(db.Float, nullable=True)
    start_date = db.Column(db.Date, nullable=True) # <-- ADD THIS LINE
    maturity_date = db.Column(db.Date, nullable=True)
    last_updated = db.Column(db.Date, nullable=False)
    # RD only: the monthly deposit. Its invested and current values are worked
    # out from the instalments (invest.recurring_deposit), never typed in.
    installment = db.Column(db.Float, nullable=True)
class PortfolioSnapshot(Owned, db.Model):
    __tablename__ = "portfolio_snapshots"

    id = db.Column(BigId, primary_key=True)
    date = db.Column(db.Date, nullable=False, index=True)
    
    total_equity_inv = db.Column(db.Float, default=0.0)
    total_equity_curr = db.Column(db.Float, default=0.0)
    
    total_mf_inv = db.Column(db.Float, default=0.0)
    total_mf_curr = db.Column(db.Float, default=0.0)
    
    total_fixed_income_inv = db.Column(db.Float, default=0.0)
    total_fixed_income_curr = db.Column(db.Float, default=0.0)
    
    total_provident_inv = db.Column(db.Float, default=0.0)
    total_provident_curr = db.Column(db.Float, default=0.0)
    
    total_gold_inv = db.Column(db.Float, default=0.0)
    total_gold_curr = db.Column(db.Float, default=0.0)
    
    grand_total_inv = db.Column(db.Float, default=0.0)
    grand_total_curr = db.Column(db.Float, default=0.0)

    synced = db.Column(db.Boolean, default=False)


# ---- Mutual funds held outside Kite (funds_service.py) ----
# Kept apart from Kite's mf_holdings so the two can never collide or count twice;
# they meet only in the day's PortfolioSnapshot and in the holdings the
# Investments page reads.

class Fund(Owned, db.Model):
    """One fund in one folio, from a CAS statement or added by hand."""
    __tablename__ = "funds"
    __table_args__ = (db.UniqueConstraint("owner_email", "amfi_code", "folio_ref", name="uq_fund_owner_code_folio"),)

    id = db.Column(BigId, primary_key=True)
    amfi_code = db.Column(db.String(12), nullable=False)
    isin = db.Column(db.String(12))
    name = db.Column(db.String(200), nullable=False)
    amc = db.Column(db.String(120))
    # The folio itself is never stored: a hash to match re-imports, and its last 4 to show.
    folio_ref = db.Column(db.String(16), nullable=False)
    folio_tail = db.Column(db.String(4))
    units = db.Column(db.Float, nullable=False, default=0.0)
    invested = db.Column(Money, nullable=False, default=0)
    source = db.Column(db.String(8), nullable=False, default="manual")   # cas | manual
    statement_to = db.Column(db.Date)   # the last CAS read for it runs up to here
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class FundTransaction(Owned, db.Model):
    """A purchase, redemption, SIP instalment… `key` keeps re-imports from doubling up."""
    __tablename__ = "fund_transactions"
    __table_args__ = (db.UniqueConstraint("owner_email", "key", name="uq_fund_tx_owner_key"),)

    id = db.Column(BigId, primary_key=True)
    fund_id = db.Column(db.BigInteger, db.ForeignKey("funds.id", ondelete="CASCADE"), nullable=False, index=True)
    date = db.Column(db.Date, nullable=False)
    kind = db.Column(db.String(24), nullable=False)      # PURCHASE, PURCHASE_SIP, REDEMPTION, STAMP_DUTY_TAX…
    amount = db.Column(Money)
    units = db.Column(db.Float)
    nav = db.Column(db.Float)
    source = db.Column(db.String(8), nullable=False)     # cas | manual | sip
    key = db.Column(db.String(40), nullable=False)


class FundSip(Owned, db.Model):
    """A monthly SIP the app adds itself, at each instalment day's NAV."""
    __tablename__ = "fund_sips"

    id = db.Column(BigId, primary_key=True)
    fund_id = db.Column(db.BigInteger, db.ForeignKey("funds.id", ondelete="CASCADE"), nullable=False, index=True)
    amount = db.Column(Money, nullable=False)
    day = db.Column(db.SmallInteger, nullable=False)     # 1–31; short months take their last day
    next_date = db.Column(db.Date, nullable=False)
    active = db.Column(db.Boolean, nullable=False, default=True)


class FundValue(Owned, db.Model):
    """What one fund (all its folios) was worth on one day."""
    __tablename__ = "fund_values"
    __table_args__ = (db.UniqueConstraint("owner_email", "date", "amfi_code", name="uq_fund_value_owner_date_code"),)

    id = db.Column(BigId, primary_key=True)
    date = db.Column(db.Date, nullable=False, index=True)
    amfi_code = db.Column(db.String(12), nullable=False)
    name = db.Column(db.String(200), nullable=False)
    units = db.Column(db.Float, nullable=False)
    nav = db.Column(db.Float, nullable=False)
    nav_date = db.Column(db.Date, nullable=False)
    invested = db.Column(db.Float, nullable=False)
    value = db.Column(db.Float, nullable=False)
# ---- Stocks and ETFs added by hand (stocks_service.py) ----
# Like funds held outside Kite: their own tables, meeting Kite's numbers only in
# the day's PortfolioSnapshot and the holdings the Investments page reads.

class Stock(Owned, db.Model):
    """One stock or ETF held, its totals worked out from its trades."""
    __tablename__ = "stocks"
    __table_args__ = (db.UniqueConstraint("owner_email", "symbol", name="uq_stock_owner_symbol"),)

    id = db.Column(BigId, primary_key=True)
    symbol = db.Column(db.String(40), nullable=False)    # NSE's, e.g. INFY or NIFTYBEES
    name = db.Column(db.String(200), nullable=False)
    isin = db.Column(db.String(12))
    quantity = db.Column(db.Float, nullable=False, default=0.0)
    invested = db.Column(Money, nullable=False, default=0)   # what's still held cost (average cost)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class StockTrade(Owned, db.Model):
    """A buy or a sell, at the price paid or got."""
    __tablename__ = "stock_trades"

    id = db.Column(BigId, primary_key=True)
    stock_id = db.Column(db.BigInteger, db.ForeignKey("stocks.id", ondelete="CASCADE"), nullable=False, index=True)
    date = db.Column(db.Date, nullable=False)
    kind = db.Column(db.String(4), nullable=False)       # BUY | SELL
    quantity = db.Column(db.Float, nullable=False)
    price = db.Column(db.Float, nullable=False)


class StockValue(Owned, db.Model):
    """What one stock was worth on one trading day."""
    __tablename__ = "stock_values"
    __table_args__ = (db.UniqueConstraint("owner_email", "date", "symbol", name="uq_stock_value_owner_date_symbol"),)

    id = db.Column(BigId, primary_key=True)
    date = db.Column(db.Date, nullable=False, index=True)
    symbol = db.Column(db.String(40), nullable=False)
    name = db.Column(db.String(200), nullable=False)
    quantity = db.Column(db.Float, nullable=False)
    price = db.Column(db.Float, nullable=False)
    invested = db.Column(db.Float, nullable=False)
    value = db.Column(db.Float, nullable=False)


class AllowedEmail(db.Model):
    __tablename__ = "allowed_emails"
    email = db.Column(db.String(120), primary_key=True)
    added_on = db.Column(db.DateTime, default=datetime.utcnow)
    # Access control (see ACCESS_CONTROL.md). role NULL = pre-RBAC guest with full access.
    role = db.Column(db.String(20), nullable=True)          # admin | member
    permissions = db.Column(db.JSON, nullable=True)         # {"modules": {...}, "money_scope": {...}}
    updated_on = db.Column(db.DateTime, nullable=True)
class TvShow(Owned, db.Model):
    __tablename__ = "tv_shows"
    __table_args__ = (db.UniqueConstraint("owner_email", "tmdb_id", name="uq_tv_shows_owner_tmdb"),)
    id = db.Column(BigId, primary_key=True)
    tmdb_id = db.Column(db.Integer, nullable=False)
    name = db.Column(db.String(255), nullable=False)
    poster_path = db.Column(db.String(255))
    status = db.Column(db.String(50), default="TO WATCH") # WATCHING, WATCHED, TO WATCH, DROPPED
    watched_episodes = db.Column(db.JSON, default=dict) # e.g. {"1": [1, 2, 3]} mapping season string to array of episode numbers
    language = db.Column(db.String(10), nullable=True) # ISO 639-1 original language, fetched from TMDB
    added_on = db.Column(db.DateTime, default=datetime.utcnow)
class TvDiaryLog(Owned, db.Model):
    __tablename__ = "tv_diary_logs"
    id = db.Column(BigId, primary_key=True)
    tv_show_id = db.Column(db.BigInteger, db.ForeignKey("tv_shows.id"), nullable=False)
    season_number = db.Column(db.Integer, nullable=True) # Null if logging the whole show
    episode_number = db.Column(db.Integer, nullable=True) # Null if logging the whole show
    date = db.Column(db.Date, nullable=False, default=date.today)
    rating = db.Column(db.Float, nullable=True) # 1-5 stars
    review = db.Column(db.Text, nullable=True)
    liked = db.Column(db.Boolean, default=False)
    rewatch = db.Column(db.Boolean, default=False)
    tags = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationship to TvShow
    tv_show = db.relationship('TvShow', backref=db.backref('diary_logs', lazy=True, cascade="all, delete-orphan"))
class TvActivityLog(Owned, db.Model):
    __tablename__ = "tv_activity_logs"
    id = db.Column(BigId, primary_key=True)
    tv_show_id = db.Column(db.BigInteger, db.ForeignKey("tv_shows.id"), nullable=False)
    action = db.Column(db.String(255), nullable=False) # e.g. "Added to library", "Status changed to WATCHED"
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    tv_show = db.relationship('TvShow', backref=db.backref('activity_logs', lazy=True, cascade="all, delete-orphan"))
class Movie(Owned, db.Model):
    __tablename__ = "movies"
    __table_args__ = (db.UniqueConstraint("owner_email", "tmdb_id", name="uq_movies_owner_tmdb"),)
    id = db.Column(BigId, primary_key=True)
    tmdb_id = db.Column(db.Integer, nullable=False)
    name = db.Column(db.String(255), nullable=False)
    poster_path = db.Column(db.String(255))
    status = db.Column(db.String(50), default="TO WATCH") # WATCHED, TO WATCH
    runtime = db.Column(db.Integer, nullable=True)  # Runtime in minutes, fetched from TMDB
    release_year = db.Column(db.Integer, nullable=True) # Release year of the movie
    release_date = db.Column(db.String(20), nullable=True) # e.g. "YYYY-MM-DD"
    director = db.Column(db.String(255), nullable=True)
    top_cast = db.Column(db.JSON, nullable=True)
    language = db.Column(db.String(10), nullable=True) # ISO 639-1 original language, fetched from TMDB
    added_on = db.Column(db.DateTime, default=datetime.utcnow)
class MovieDiaryLog(Owned, db.Model):
    __tablename__ = "movie_diary_logs"
    id = db.Column(BigId, primary_key=True)
    movie_id = db.Column(db.BigInteger, db.ForeignKey("movies.id"), nullable=False)
    date = db.Column(db.Date, nullable=False, default=date.today)
    rating = db.Column(db.Float, nullable=True) # 1-5 stars
    review = db.Column(db.Text, nullable=True)
    liked = db.Column(db.Boolean, default=False)
    rewatch = db.Column(db.Boolean, default=False)
    tags = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationship to Movie
    movie = db.relationship('Movie', backref=db.backref('diary_logs', lazy=True, cascade="all, delete-orphan"))
class Budget(Owned, db.Model):
    __tablename__ = "budgets"
    __table_args__ = (db.UniqueConstraint("owner_email", "category", name="uq_budgets_owner_category"),)
    id = db.Column(BigId, primary_key=True)
    category = db.Column(db.String(100), nullable=False)
    monthly_limit = db.Column(Money, nullable=False)
class BalanceAdjustment(Owned, db.Model):
    """A balance set by hand (override, Sheet sync) rather than by a transaction.
    Kept so the running-balance column can account for the jump."""
    __tablename__ = "balance_adjustments"
    __table_args__ = (
        db.ForeignKeyConstraint(['owner_email', 'account'], ['accounts.owner_email', 'accounts.account'],
                                name='fk_balance_adjustments_account'),
    )
    # Epoch ms when it was made, the same scale as transaction ids, so both sort
    # into one ledger by (date, id).
    id = db.Column(BigId, primary_key=True)
    account = db.Column(db.String(50), nullable=False, index=True)
    date = db.Column(db.Date, nullable=False)
    delta = db.Column(Money, nullable=False)
    reason = db.Column(db.String(40))
class Share(db.Model):
    """owner_email lets viewer_email see some of their data, read-only.
    modules: the ones shared, e.g. ["money", "invest"]."""
    __tablename__ = "shares"
    owner_email = db.Column(db.String(120), primary_key=True)
    viewer_email = db.Column(db.String(120), primary_key=True, index=True)
    modules = db.Column(db.JSON, nullable=False, default=list)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
class AccessRequest(db.Model):
    """Someone not yet allowed tried to sign in; an admin approves or declines."""
    __tablename__ = "access_requests"
    email = db.Column(db.String(120), primary_key=True)
    name = db.Column(db.String(120))
    requested_at = db.Column(db.DateTime, default=datetime.utcnow)
class UserSettings(db.Model):
    """One person's preferences that follow them across devices."""
    __tablename__ = "user_settings"
    email = db.Column(db.String(120), primary_key=True)
    letterboxd_username = db.Column(db.String(60))
    # Kite's holdings: 'manual' (worth changes with a sync) or 'daily' (repriced each day).
    kite_valuation = db.Column(db.String(10))
    kite_priced_at = db.Column(db.DateTime)   # IST, the last time they were repriced
    kite_quoted_at = db.Column(db.DateTime)   # IST, when the latest stock price Yahoo gave traded
    kite_quotes_seen_at = db.Column(db.DateTime)   # IST, the last time Yahoo answered with stock prices
    stocks_priced_at = db.Column(db.DateTime)      # IST, the last time stocks added by hand were priced
    stocks_quoted_at = db.Column(db.DateTime)      # IST, when the latest of their prices traded
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
class DeviceToken(db.Model):
    """A phone that wants push alerts (low balance), per signed-in user."""
    __tablename__ = "device_tokens"
    token = db.Column(db.String(255), primary_key=True)
    email = db.Column(db.String(120), nullable=False, index=True)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow)
class Routine(db.Model):
    """A habit, challenge or recurring chore on the Routines page. Personal:
    every query is scoped to owner_email. What's due when, streaks and scores are
    worked out on the phone from these rows and their check-ins."""
    __tablename__ = "routines"
    # BIGSERIAL on Postgres; SQLite (the API tests) only auto-numbers INTEGER keys.
    id = db.Column(db.BigInteger().with_variant(db.Integer, "sqlite"), primary_key=True)
    owner_email = db.Column(db.String(120), nullable=False, index=True)
    name = db.Column(db.String(60), nullable=False)
    emoji = db.Column(db.String(16))
    kind = db.Column(db.String(8), nullable=False, default="build")       # build | avoid
    schedule = db.Column(db.String(10), nullable=False, default="daily")  # daily | days | weekly | monthly | interval
    days = db.Column(db.SmallInteger)       # "days": weekday bitmask, Mon=1 … Sun=64
    target = db.Column(db.SmallInteger)     # "weekly" / "monthly": times per period
    every = db.Column(db.SmallInteger)      # "interval": every N …
    unit = db.Column(db.String(6))          # … day | week | month
    # First day it counts; for "interval", the first due date.
    start_date = db.Column(db.Date, nullable=False)
    end_date = db.Column(db.Date)           # a challenge's last day, inclusive
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    archived = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
class RoutineCheckIn(db.Model):
    """One day's answer for a routine: done, missed or skipped (a genuine reason)."""
    __tablename__ = "routine_checkins"
    __table_args__ = (db.UniqueConstraint("routine_id", "date", name="uq_routine_checkin_day"),)
    id = db.Column(db.BigInteger().with_variant(db.Integer, "sqlite"), primary_key=True)
    routine_id = db.Column(db.BigInteger, db.ForeignKey("routines.id", ondelete="CASCADE"), nullable=False)
    date = db.Column(db.Date, nullable=False)
    status = db.Column(db.String(8), nullable=False)  # done | missed | skipped
    note = db.Column(db.String(120))
    updated_at = db.Column(db.DateTime, default=datetime.utcnow)


# ---- The private vault (blueprints/vault.py) ----
# Investments locked with a key only their owner's devices hold. The server keeps
# ciphertext it can't read; see the blueprint's docstring for how the keys fit.

class VaultKey(db.Model):
    """One person's vault keys, every secret in them wrapped on their devices."""
    __tablename__ = "vault_keys"
    email = db.Column(db.String(120), primary_key=True)
    salt = db.Column(db.String(64), nullable=False)          # PBKDF2 salt for the passphrase
    iterations = db.Column(db.Integer, nullable=False)
    wrapped_key = db.Column(db.Text, nullable=False)          # the data key, under the passphrase
    recovery_salt = db.Column(db.String(64), nullable=False)
    recovery_wrapped_key = db.Column(db.Text, nullable=False)  # the data key, under the recovery key
    public_key = db.Column(db.Text, nullable=False)           # for friends to be given the data key
    wrapped_private_key = db.Column(db.Text, nullable=False)  # its private half, under the data key
    # off: investments readable as before | moving: being locked in | on: locked in the vault
    state = db.Column(db.String(8), nullable=False, default="off")
    state_at = db.Column(db.DateTime, default=datetime.utcnow)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class VaultItem(Owned, db.Model):
    """A piece of the locked investments: ciphertext, and a revision so two
    devices saving at once can't overwrite each other."""
    __tablename__ = "vault_items"
    __table_args__ = (db.PrimaryKeyConstraint("owner_email", "item_id"),)
    item_id = db.Column(db.String(40), nullable=False)
    payload = db.Column(db.Text, nullable=False)
    rev = db.Column(db.Integer, nullable=False, default=1)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class VaultGrant(db.Model):
    """owner_email's data key, wrapped for viewer_email's public key: a friend
    Investments is shared with can open the vault, read-only."""
    __tablename__ = "vault_grants"
    owner_email = db.Column(db.String(120), primary_key=True)
    viewer_email = db.Column(db.String(120), primary_key=True, index=True)
    viewer_key = db.Column(db.Text, nullable=False)       # the public key it was wrapped for
    ephemeral_key = db.Column(db.Text, nullable=False)
    wrapped_key = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


# Every query on an Owned table is limited to the signed-in person (tenancy.py).
install_owner_filter(Owned)
