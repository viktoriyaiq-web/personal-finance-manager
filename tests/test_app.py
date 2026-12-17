import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pytest
import app as finance_app

@pytest.fixture
def client(tmp_path):
    db_path = tmp_path / 'test.db'
    finance_app.app.config.update(TESTING=True, DATABASE=str(db_path), SECRET_KEY='test-secret')
    with finance_app.app.app_context():
        finance_app.init_db()
    with finance_app.app.test_client() as client:
        yield client


def token(client):
    with client.session_transaction() as sess:
        sess['_csrf_token'] = 'test-token'
    return 'test-token'


def test_balance_income_expense_and_transfer(client):
    csrf = token(client)
    client.post('/accounts', data={'_csrf_token': csrf, 'name': 'Первый', 'initial_balance': '10000'})
    client.post('/accounts', data={'_csrf_token': csrf, 'name': 'Второй', 'initial_balance': '0'})
    client.post('/categories', data={'_csrf_token': csrf, 'name': 'Зарплата', 'type': 'income'})
    client.post('/categories', data={'_csrf_token': csrf, 'name': 'Покупки', 'type': 'expense'})
    with finance_app.app.app_context():
        db = finance_app.get_db()
        a1, a2 = [r['id'] for r in db.execute('SELECT id FROM accounts ORDER BY id')]
        income = db.execute("SELECT id FROM categories WHERE type='income'").fetchone()['id']
        expense = db.execute("SELECT id FROM categories WHERE type='expense'").fetchone()['id']
    client.post('/operations', data={'_csrf_token': csrf, 'operation_date':'2026-12-01', 'type':'income', 'amount':'5000', 'account_id':a1, 'category_id':income})
    client.post('/operations', data={'_csrf_token': csrf, 'operation_date':'2026-12-02', 'type':'expense', 'amount':'2000', 'account_id':a1, 'category_id':expense})
    with finance_app.app.app_context():
        balances = finance_app.account_balances()
        assert balances[0]['balance'] == 1300000
        assert balances[1]['balance'] == 0
    client.post('/operations', data={'_csrf_token': csrf, 'operation_date':'2026-12-03', 'type':'transfer', 'amount':'3000', 'account_id':a1, 'target_account_id':a2})
    with finance_app.app.app_context():
        balances = finance_app.account_balances()
        assert balances[0]['balance'] == 1000000
        assert balances[1]['balance'] == 300000
        assert sum(row['balance'] for row in balances) == 1300000
        totals = finance_app.get_db().execute("SELECT SUM(CASE WHEN type='income' THEN amount ELSE 0 END) income, SUM(CASE WHEN type='expense' THEN amount ELSE 0 END) expense FROM operations").fetchone()
        assert totals['income'] == 500000
        assert totals['expense'] == 200000


def test_transfer_to_same_account_is_rejected(client):
    csrf = token(client)
    client.post('/accounts', data={'_csrf_token': csrf, 'name': 'Один', 'initial_balance': '100'})
    with finance_app.app.app_context():
        account_id = finance_app.get_db().execute('SELECT id FROM accounts').fetchone()['id']
    response = client.post('/operations', data={'_csrf_token': csrf, 'operation_date':'2026-12-01', 'type':'transfer', 'amount':'10', 'account_id':account_id, 'target_account_id':account_id})
    assert response.status_code == 200
    with finance_app.app.app_context():
        assert finance_app.get_db().execute('SELECT COUNT(*) FROM operations').fetchone()[0] == 0


def test_goal_zero_saved_amount_is_allowed(client):
    csrf = token(client)
    response = client.post('/goals', data={'_csrf_token':csrf, 'name':'План', 'target_amount':'1000', 'saved_amount':'0'})
    assert response.status_code == 302
    with finance_app.app.app_context():
        row = finance_app.get_db().execute('SELECT * FROM goals').fetchone()
        assert row['saved_amount'] == 0
