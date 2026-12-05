"""API tests for adding accounts (POST /api/accounts in blueprints/money.py), on a
throwaway in-memory SQLite database with the routines tests' isolated setup:
no .env, dummy secrets, stubbed Firebase.

    cd backend && python -m unittest discover -s tests
"""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_routines_api as setup  # noqa: E402  (stubs the environment and access)
from flask import Flask  # noqa: E402

# The money blueprint sends low-balance pushes; nothing here sends one.
sys.modules["firebase_admin"].messaging = types.SimpleNamespace()

from blueprints.money import money_bp  # noqa: E402
from extensions import db  # noqa: E402

OWNER = setup.OWNER                      # full money access
SCOPED = "scoped@test.dev"               # money edit, but only some categories
READER = "reader@test.dev"               # money view only
setup._PERMISSIONS[SCOPED] = {"modules": {"money": "edit"}, "money_scope": {"categories": ["Food"]}}
setup._PERMISSIONS[READER] = {"modules": {"money": "view"}}


class AccountsApiTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(SQLALCHEMY_DATABASE_URI="sqlite://", TESTING=True)
        db.init_app(self.app)
        self.app.register_blueprint(money_bp)
        with self.app.app_context():
            db.create_all()
        self.client = self.app.test_client()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()

    def add(self, email=OWNER, **body):
        return self.client.post("/api/accounts", json=body, headers={"Authorization": f"Bearer {setup._token(email)}"})

    def accounts(self):
        resp = self.client.get("/api/accounts", headers={"Authorization": f"Bearer {setup._token(OWNER)}"})
        return {a["account"]: a for a in resp.get_json()}

    def test_a_savings_account_tracks_its_balance_and_floor(self):
        resp = self.add(name="  hdfc   bank ", type="savings", balance="1500.456", min_balance=1000)
        self.assertEqual(resp.status_code, 200, resp.get_json())
        account = resp.get_json()["account"]
        self.assertEqual(account["account"], "hdfc bank")
        self.assertTrue(account["balance_tracked"])
        self.assertAlmostEqual(account["balance"], 1500.46)
        self.assertEqual(account["min_balance"], 1000)
        self.assertIn("hdfc bank", self.accounts())

    def test_a_savings_account_needs_no_balance_or_floor(self):
        account = self.add(name="Cash", type="savings", balance="", min_balance=None).get_json()["account"]
        self.assertEqual((account["balance"], account["min_balance"]), (0, None))

    def test_a_credit_card_is_named_cc_and_listed_like_the_others_at_zero(self):
        for typed, expected in [("AXIS REWARDS", "CC-AXIS REWARDS"), ("cc sbi 1234", "CC-sbi 1234"), ("CC-HDFC", "CC-HDFC")]:
            with self.subTest(typed=typed):
                resp = self.add(name=typed, type="credit_card", balance=5000, min_balance=100)
                self.assertEqual(resp.status_code, 200, resp.get_json())
                account = resp.get_json()["account"]
                self.assertEqual(account["account"], expected)
                # Tracked like the existing cards, so it's listed where they are...
                self.assertTrue(account["balance_tracked"])
                # ...at nothing, with no floor: a card's balance never moves.
                self.assertEqual((account["balance"], account["min_balance"]), (0, None))

    def test_new_accounts_are_offered_before_they_have_transactions(self):
        from blueprints.money_query import money_query_bp
        self.app.register_blueprint(money_query_bp)
        self.add(name="HDFC", type="savings")
        self.add(name="AXIS", type="credit_card")
        resp = self.client.get("/api/money/meta", headers={"Authorization": f"Bearer {setup._token(OWNER)}"})
        self.assertEqual(resp.status_code, 200, resp.get_json())
        self.assertEqual(resp.get_json()["accounts"], ["CC-AXIS", "HDFC"])

    def test_accounts_come_most_used_first(self):
        from datetime import date, timedelta
        from blueprints.money_query import money_query_bp
        from models import Transaction
        self.app.register_blueprint(money_query_bp)
        for name in ("AAA", "IDBI", "KOTAK", "OLD", "ZED"):
            self.add(name=name, type="savings")
        self.add(name="AXIS", type="credit_card")
        today, long_ago = date.today(), date.today() - timedelta(days=400)
        uses = {"KOTAK": [today] * 3, "CC-AXIS": [today] * 2, "IDBI": [today] * 2 + [long_ago],
                "OLD": [long_ago] * 9, "ZED": [long_ago]}
        with self.app.app_context():
            n = 0
            for account, days in uses.items():
                for d in days:
                    n += 1
                    db.session.add(Transaction(id=n, owner_email=OWNER, account=account, date=d, month=d.replace(day=1),
                                               type="Debit", heading="Food", amount=10))
            db.session.commit()
        # Recent use first, then all-time use (a put-away account drops down), then
        # by name; one with nothing on it comes last.
        expected = ["KOTAK", "IDBI", "CC-AXIS", "OLD", "ZED", "AAA"]
        resp = self.client.get("/api/accounts", headers={"Authorization": f"Bearer {setup._token(OWNER)}"})
        self.assertEqual([a["account"] for a in resp.get_json()], expected)
        auth = {"Authorization": f"Bearer {setup._token(OWNER)}"}
        from unittest import mock
        import blueprints.money_query as mq
        with mock.patch.object(mq, "_meta_fingerprint", return_value="same"), mock.patch.dict(mq._meta_cache, clear=True):
            for _ in range(2):  # the second read is served from the cache
                self.assertEqual(self.client.get("/api/money/meta", headers=auth).get_json()["accounts"], expected)
            self.assertEqual(len(mq._meta_cache), 1)

    def test_names_are_unique_whatever_the_case(self):
        self.add(name="KOTAK", type="savings")
        resp = self.add(name="kotak", type="savings")
        self.assertEqual(resp.status_code, 409)
        self.assertIn("KOTAK", resp.get_json()["message"])
        self.add(name="AXIS", type="credit_card")
        self.assertEqual(self.add(name="cc-axis", type="credit_card").status_code, 409)

    def test_bad_input_is_refused(self):
        bad = [
            {"name": "X", "type": "current"},
            {"name": "", "type": "savings"},
            {"name": "CC Cheat", "type": "savings"},
            {"name": "cc-", "type": "credit_card"},
            {"name": "x" * 51, "type": "savings"},
            {"name": "Y", "type": "savings", "balance": "lots"},
            {"name": "Y", "type": "savings", "min_balance": -5},
            {"name": "Y", "type": "savings", "balance": "nan"},
        ]
        for body in bad:
            with self.subTest(body=body):
                self.assertEqual(self.add(**body).status_code, 400)
        self.assertEqual(self.accounts(), {})

    def test_only_full_money_access_can_add(self):
        self.assertEqual(self.add(SCOPED, name="Z", type="savings").status_code, 403)
        self.assertEqual(self.add(READER, name="Z", type="savings").status_code, 403)
        self.assertEqual(self.accounts(), {})


class DeleteAndRealBalanceTest(unittest.TestCase):
    """DELETE /api/accounts and the real balance set by hand (PUT /api/accounts).
    Borrows AccountsApiTest's setup rather than inheriting, so its tests don't run twice."""
    tearDown = AccountsApiTest.tearDown
    add = AccountsApiTest.add
    accounts = AccountsApiTest.accounts

    def setUp(self):
        AccountsApiTest.setUp(self)
        from blueprints.money_query import money_query_bp
        self.app.register_blueprint(money_query_bp)  # before the first request, as Flask needs

    def call(self, method, path, body=None, email=OWNER):
        return self.client.open(path, method=method, json=body,
                                headers={"Authorization": f"Bearer {setup._token(email)}"})

    def delete(self, name, email=OWNER):
        from urllib.parse import quote
        return self.call("DELETE", f"/api/accounts?account={quote(name)}", email=email)

    def everything(self):
        resp = self.call("GET", "/api/accounts?include_archived=1")
        return {a["account"]: a for a in resp.get_json()}

    def spend_on(self, account):
        from datetime import date
        from models import Transaction
        with self.app.app_context():
            n = Transaction.query.count() + 1
            db.session.add(Transaction(id=n, owner_email=OWNER, account=account, date=date.today(),
                                       month=date.today().replace(day=1), type="Debit", heading="Food", amount=10))
            db.session.commit()

    def meta_accounts(self):
        from unittest import mock
        import blueprints.money_query as mq
        with mock.patch.object(mq, "_meta_fingerprint", return_value=None):
            return self.call("GET", "/api/money/meta").get_json()["accounts"]

    def test_an_account_with_no_transactions_goes_for_good(self):
        self.add(name="HDFC", type="savings", balance=500)
        self.call("PUT", "/api/accounts", {"account": "HDFC", "balance": 900})  # a hand-set jump, kept as an adjustment
        resp = self.delete("HDFC")
        self.assertEqual(resp.status_code, 200, resp.get_json())
        self.assertEqual(resp.get_json(), {"success": True, "deleted": True, "archived": False, "transactions": 0})
        self.assertNotIn("HDFC", self.everything())
        from models import BalanceAdjustment
        with self.app.app_context():
            self.assertEqual(BalanceAdjustment.query.count(), 0)
        # The name is free again.
        self.assertEqual(self.add(name="HDFC", type="savings").status_code, 200)

    def test_an_account_with_history_is_hidden_and_keeps_it(self):
        self.add(name="KOTAK", type="savings", balance=1000)
        self.add(name="IDBI", type="savings")
        self.spend_on("KOTAK")
        self.spend_on("KOTAK")
        resp = self.delete("KOTAK")
        self.assertEqual(resp.get_json(), {"success": True, "deleted": False, "archived": True, "transactions": 2})
        # Out of balances, totals and pickers...
        self.assertEqual(list(self.accounts()), ["IDBI"])
        self.assertEqual(self.meta_accounts(), ["IDBI"])
        # ...but listed for Settings, and its transactions are all still there.
        self.assertTrue(self.everything()["KOTAK"]["archived"])
        self.assertFalse(self.everything()["IDBI"]["archived"])
        from models import Transaction
        with self.app.app_context():
            self.assertEqual(Transaction.query.filter_by(account="KOTAK").count(), 2)
        # Adding it again points at bringing it back rather than clashing silently.
        clash = self.add(name="kotak", type="savings")
        self.assertEqual(clash.status_code, 409)
        self.assertIn("bring it back", clash.get_json()["message"])
        # Brought back, it's everywhere again, balance and all.
        self.assertEqual(self.call("PUT", "/api/accounts", {"account": "KOTAK", "archived": False}).status_code, 200)
        self.assertEqual(self.accounts()["KOTAK"]["balance"], 1000)
        self.assertIn("KOTAK", self.meta_accounts())

    def test_the_real_balance_can_be_set_and_cleared_by_hand(self):
        self.add(name="SBI", type="savings", balance=700)
        self.assertEqual(self.call("PUT", "/api/accounts", {"account": "SBI", "real_balance": "1234.567"}).status_code, 200)
        self.assertEqual(self.accounts()["SBI"]["real_balance"], 1234.57)
        # The tracked balance is left alone: the two are compared, not merged.
        self.assertEqual(self.accounts()["SBI"]["balance"], 700)
        self.assertEqual(self.call("PUT", "/api/accounts", {"account": "SBI", "real_balance": ""}).status_code, 200)
        self.assertIsNone(self.accounts()["SBI"]["real_balance"])
        self.assertEqual(self.call("PUT", "/api/accounts", {"account": "SBI", "real_balance": "lots"}).status_code, 400)

    def test_only_full_money_access_can_delete(self):
        self.add(name="AXIS", type="credit_card")
        for email in (SCOPED, READER):
            with self.subTest(email=email):
                self.assertEqual(self.delete("CC-AXIS", email).status_code, 403)
        self.assertIn("CC-AXIS", self.accounts())

    def test_deleting_an_unknown_account_is_a_404(self):
        self.assertEqual(self.delete("NOPE").status_code, 404)
        self.assertEqual(self.call("DELETE", "/api/accounts").status_code, 404)


if __name__ == "__main__":
    unittest.main()
