import os
import secrets
import sqlite3
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import wraps
from pathlib import Path

from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get('DATABASE_PATH', BASE_DIR / 'finance.db'))

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'local-development-key-change-me')
app.config['DATABASE'] = str(DB_PATH)


def get_db():
    if 'db' not in g:
        g.db = sqlite3.connect(app.config['DATABASE'])
        g.db.row_factory = sqlite3.Row
        g.db.execute('PRAGMA foreign_keys = ON')
    return g.db


@app.teardown_appcontext
def close_db(_error=None):
    db = g.pop('db', None)
    if db is not None:
        db.close()


def init_db():
    db = get_db()
    db.executescript('''
    CREATE TABLE IF NOT EXISTS accounts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        initial_balance INTEGER NOT NULL DEFAULT 0,
        is_active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS categories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        type TEXT NOT NULL CHECK(type IN ('income','expense')),
        UNIQUE(name, type)
    );
    CREATE TABLE IF NOT EXISTS operations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        operation_date TEXT NOT NULL,
        type TEXT NOT NULL CHECK(type IN ('income','expense','transfer')),
        amount INTEGER NOT NULL CHECK(amount > 0),
        account_id INTEGER NOT NULL REFERENCES accounts(id),
        category_id INTEGER REFERENCES categories(id),
        target_account_id INTEGER REFERENCES accounts(id),
        comment TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CHECK((type = 'transfer' AND target_account_id IS NOT NULL AND category_id IS NULL)
           OR (type IN ('income','expense') AND target_account_id IS NULL AND category_id IS NOT NULL))
    );
    CREATE TABLE IF NOT EXISTS goals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        target_amount INTEGER NOT NULL CHECK(target_amount > 0),
        saved_amount INTEGER NOT NULL DEFAULT 0 CHECK(saved_amount >= 0),
        deadline TEXT
    );
    ''')
    db.commit()


def money_to_cents(value):
    try:
        amount = Decimal(str(value).replace(',', '.')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        raise ValueError('Введите корректную сумму.')
    if not amount.is_finite() or amount <= 0:
        raise ValueError('Сумма должна быть больше нуля.')
    return int(amount * 100)


def cents_to_money(cents):
    return f'{Decimal(cents) / 100:,.2f}'.replace(',', ' ').replace('.', ',')


@app.template_filter('money')
def money_filter(cents):
    return cents_to_money(cents or 0)


def csrf_token():
    if '_csrf_token' not in session:
        session['_csrf_token'] = secrets.token_hex(16)
    return session['_csrf_token']


app.jinja_env.globals['csrf_token'] = csrf_token


@app.before_request
def protect_forms():
    if request.method == 'POST':
        sent = request.form.get('_csrf_token', '')
        expected = session.get('_csrf_token', '')
        if not sent or not expected or not secrets.compare_digest(sent, expected):
            abort(400, description='Не удалось проверить запрос. Обновите страницу и повторите действие.')


def account_balances():
    db = get_db()
    rows = db.execute('''
        SELECT a.id, a.name, a.initial_balance, a.is_active,
        a.initial_balance
          + COALESCE(SUM(CASE
              WHEN o.type='income' AND o.account_id=a.id THEN o.amount
              WHEN o.type='expense' AND o.account_id=a.id THEN -o.amount
              WHEN o.type='transfer' AND o.account_id=a.id THEN -o.amount
              WHEN o.type='transfer' AND o.target_account_id=a.id THEN o.amount
              ELSE 0 END), 0) AS balance
        FROM accounts a LEFT JOIN operations o
          ON o.account_id=a.id OR o.target_account_id=a.id
        GROUP BY a.id ORDER BY a.id
    ''').fetchall()
    return rows


def get_filters():
    db = get_db()
    accounts = db.execute('SELECT * FROM accounts ORDER BY name').fetchall()
    categories = db.execute('SELECT * FROM categories ORDER BY type, name').fetchall()
    return accounts, categories


@app.route('/')
def dashboard():
    db = get_db()
    today = date.today()
    month_start = today.replace(day=1).isoformat()
    month_end = today.isoformat()
    balances = account_balances()
    totals = db.execute('''SELECT
        COALESCE(SUM(CASE WHEN type='income' THEN amount ELSE 0 END),0) income,
        COALESCE(SUM(CASE WHEN type='expense' THEN amount ELSE 0 END),0) expense
        FROM operations WHERE operation_date BETWEEN ? AND ?''', (month_start, month_end)).fetchone()
    recent = db.execute('''SELECT o.*, a.name account_name, ta.name target_name, c.name category_name
        FROM operations o JOIN accounts a ON a.id=o.account_id
        LEFT JOIN accounts ta ON ta.id=o.target_account_id
        LEFT JOIN categories c ON c.id=o.category_id
        ORDER BY o.operation_date DESC, o.id DESC LIMIT 6''').fetchall()
    goals = db.execute('SELECT * FROM goals ORDER BY id DESC LIMIT 3').fetchall()
    return render_template('dashboard.html', balances=balances, totals=totals, recent=recent, goals=goals,
                           month_label=today.strftime('%m.%Y'))


@app.route('/accounts', methods=['GET', 'POST'])
def accounts_page():
    db = get_db()
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        try:
            if not name:
                raise ValueError('Укажите название счёта.')
            raw = request.form.get('initial_balance', '0').strip() or '0'
            initial = int((Decimal(raw.replace(',', '.')).quantize(Decimal('0.01')) * 100))
            db.execute('INSERT INTO accounts(name, initial_balance) VALUES (?,?)', (name, initial))
            db.commit()
            flash('Счёт добавлен.', 'success')
            return redirect(url_for('accounts_page'))
        except (ValueError, InvalidOperation):
            flash('Проверьте название и начальный остаток счёта.', 'error')
    return render_template('accounts.html', accounts=account_balances())


@app.post('/accounts/<int:account_id>/archive')
def archive_account(account_id):
    db = get_db()
    row = db.execute('SELECT id FROM accounts WHERE id=?', (account_id,)).fetchone()
    if row is None:
        abort(404)
    db.execute('UPDATE accounts SET is_active=0 WHERE id=?', (account_id,))
    db.commit()
    flash('Счёт архивирован.', 'success')
    return redirect(url_for('accounts_page'))


@app.route('/categories', methods=['GET', 'POST'])
def categories_page():
    db = get_db()
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        kind = request.form.get('type', '')
        if not name or kind not in ('income', 'expense'):
            flash('Укажите название и тип категории.', 'error')
        else:
            try:
                db.execute('INSERT INTO categories(name,type) VALUES (?,?)', (name, kind))
                db.commit()
                flash('Категория добавлена.', 'success')
                return redirect(url_for('categories_page'))
            except sqlite3.IntegrityError:
                flash('Такая категория уже существует.', 'error')
    categories = db.execute('SELECT * FROM categories ORDER BY type,name').fetchall()
    return render_template('categories.html', categories=categories)


@app.route('/operations', methods=['GET', 'POST'])
def operations_page():
    db = get_db()
    accounts, categories = get_filters()
    if request.method == 'POST':
        try:
            op_date = request.form.get('operation_date', '')
            date.fromisoformat(op_date)
            kind = request.form.get('type', '')
            amount = money_to_cents(request.form.get('amount', ''))
            account_id = int(request.form.get('account_id', ''))
            comment = request.form.get('comment', '').strip()
            if not db.execute('SELECT id FROM accounts WHERE id=? AND is_active=1', (account_id,)).fetchone():
                raise ValueError('Выберите действующий счёт.')
            if kind in ('income', 'expense'):
                category_id = int(request.form.get('category_id', ''))
                if not db.execute('SELECT id FROM categories WHERE id=? AND type=?', (category_id, kind)).fetchone():
                    raise ValueError('Выберите категорию подходящего типа.')
                db.execute('''INSERT INTO operations(operation_date,type,amount,account_id,category_id,comment)
                              VALUES (?,?,?,?,?,?)''', (op_date, kind, amount, account_id, category_id, comment))
            elif kind == 'transfer':
                target_id = int(request.form.get('target_account_id', ''))
                if target_id == account_id:
                    raise ValueError('Нельзя переводить деньги на тот же счёт.')
                if not db.execute('SELECT id FROM accounts WHERE id=? AND is_active=1', (target_id,)).fetchone():
                    raise ValueError('Выберите действующий счёт-получатель.')
                db.execute('''INSERT INTO operations(operation_date,type,amount,account_id,target_account_id,comment)
                              VALUES (?,?,?,?,?,?)''', (op_date, kind, amount, account_id, target_id, comment))
            else:
                raise ValueError('Выберите тип операции.')
            db.commit()
            flash('Операция сохранена.', 'success')
            return redirect(url_for('operations_page'))
        except (ValueError, InvalidOperation, TypeError):
            flash('Не удалось сохранить операцию. Проверьте дату, сумму, счёт и категорию.', 'error')
    query = '''SELECT o.*, a.name account_name, ta.name target_name, c.name category_name
               FROM operations o JOIN accounts a ON a.id=o.account_id
               LEFT JOIN accounts ta ON ta.id=o.target_account_id
               LEFT JOIN categories c ON c.id=o.category_id WHERE 1=1'''
    params = []
    start = request.args.get('start', '').strip()
    end = request.args.get('end', '').strip()
    account_filter = request.args.get('account_id', '').strip()
    category_filter = request.args.get('category_id', '').strip()
    if start:
        query += ' AND o.operation_date >= ?'; params.append(start)
    if end:
        query += ' AND o.operation_date <= ?'; params.append(end)
    if account_filter:
        query += ' AND (o.account_id=? OR o.target_account_id=?)'; params.extend([account_filter, account_filter])
    if category_filter:
        query += ' AND o.category_id=?'; params.append(category_filter)
    query += ' ORDER BY o.operation_date DESC, o.id DESC'
    operations = db.execute(query, params).fetchall()
    return render_template('operations.html', operations=operations, accounts=accounts, categories=categories,
                           today=date.today().isoformat(), filters=request.args)


@app.route('/operations/<int:operation_id>/edit', methods=['GET', 'POST'])
def edit_operation(operation_id):
    db = get_db()
    operation = db.execute('SELECT * FROM operations WHERE id=?', (operation_id,)).fetchone()
    if operation is None:
        abort(404)
    accounts, categories = get_filters()
    if request.method == 'POST':
        try:
            op_date = request.form.get('operation_date', '')
            date.fromisoformat(op_date)
            kind = request.form.get('type', '')
            amount = money_to_cents(request.form.get('amount', ''))
            account_id = int(request.form.get('account_id', ''))
            comment = request.form.get('comment', '').strip()
            if not db.execute('SELECT id FROM accounts WHERE id=? AND is_active=1', (account_id,)).fetchone():
                raise ValueError
            if kind in ('income', 'expense'):
                category_id = int(request.form.get('category_id', ''))
                if not db.execute('SELECT id FROM categories WHERE id=? AND type=?', (category_id, kind)).fetchone():
                    raise ValueError
                db.execute("UPDATE operations SET operation_date=?,type=?,amount=?,account_id=?,category_id=?,target_account_id=NULL,comment=? WHERE id=?",
                           (op_date, kind, amount, account_id, category_id, comment, operation_id))
            elif kind == 'transfer':
                target_id = int(request.form.get('target_account_id', ''))
                if target_id == account_id or not db.execute('SELECT id FROM accounts WHERE id=? AND is_active=1', (target_id,)).fetchone():
                    raise ValueError
                db.execute("UPDATE operations SET operation_date=?,type=?,amount=?,account_id=?,category_id=NULL,target_account_id=?,comment=? WHERE id=?",
                           (op_date, kind, amount, account_id, target_id, comment, operation_id))
            else:
                raise ValueError
            db.commit()
            flash('Изменения сохранены.', 'success')
            return redirect(url_for('operations_page'))
        except (ValueError, InvalidOperation, TypeError):
            flash('Проверьте дату, сумму, счёт и категорию.', 'error')
    return render_template('edit_operation.html', operation=operation, accounts=accounts, categories=categories)


@app.post('/operations/<int:operation_id>/delete')
def delete_operation(operation_id):
    db = get_db()
    db.execute('DELETE FROM operations WHERE id=?', (operation_id,))
    db.commit()
    flash('Операция удалена.', 'success')
    return redirect(url_for('operations_page'))


@app.route('/goals', methods=['GET', 'POST'])
def goals_page():
    db = get_db()
    if request.method == 'POST':
        action = request.form.get('action', 'create')
        try:
            if action == 'update':
                goal_id = int(request.form.get('goal_id', ''))
                raw_saved = Decimal(request.form.get('saved_amount', '0').replace(',', '.')).quantize(Decimal('0.01'))
                if raw_saved < 0:
                    raise ValueError
                saved = int(raw_saved * 100)
                db.execute('UPDATE goals SET saved_amount=? WHERE id=?', (saved, goal_id))
            else:
                name = request.form.get('name', '').strip()
                target = money_to_cents(request.form.get('target_amount', ''))
                saved_raw = request.form.get('saved_amount', '0').strip() or '0'
                saved = int(Decimal(saved_raw.replace(',', '.')).quantize(Decimal('0.01')) * 100)
                deadline = request.form.get('deadline', '').strip() or None
                if not name or saved < 0:
                    raise ValueError
                db.execute('INSERT INTO goals(name,target_amount,saved_amount,deadline) VALUES (?,?,?,?)',
                           (name, target, saved, deadline))
            db.commit()
            flash('Цель сохранена.', 'success')
            return redirect(url_for('goals_page'))
        except (ValueError, InvalidOperation, TypeError):
            flash('Проверьте название и суммы. Целевая сумма должна быть больше нуля.', 'error')
    goals = db.execute('SELECT * FROM goals ORDER BY id DESC').fetchall()
    return render_template('goals.html', goals=goals)


@app.post('/goals/<int:goal_id>/delete')
def delete_goal(goal_id):
    db = get_db()
    db.execute('DELETE FROM goals WHERE id=?', (goal_id,))
    db.commit()
    flash('Цель удалена.', 'success')
    return redirect(url_for('goals_page'))


@app.cli.command('init-db')
def init_db_command():
    init_db()
    print('База данных подготовлена.')


@app.cli.command('seed')
def seed_command():
    init_db()
    db = get_db()
    if db.execute('SELECT COUNT(*) FROM accounts').fetchone()[0]:
        print('Данные уже есть. Примеры не добавлены повторно.')
        return
    accounts = [('Основной счёт', 2500000), ('Накопительный счёт', 800000)]
    db.executemany('INSERT INTO accounts(name,initial_balance) VALUES (?,?)', accounts)
    categories = [('Зарплата','income'),('Подработка','income'),('Подарки','income'),
                  ('Продукты','expense'),('Транспорт','expense'),('Развлечения','expense')]
    db.executemany('INSERT INTO categories(name,type) VALUES (?,?)', categories)
    acc1, acc2 = [r['id'] for r in db.execute('SELECT id FROM accounts ORDER BY id').fetchall()]
    cat = {(r['name'],r['type']):r['id'] for r in db.execute('SELECT * FROM categories')}
    sample = [
        ('2026-11-01','income',850000,acc1,cat[('Зарплата','income')],None,'Учебный пример'),
        ('2026-11-03','expense',125000,acc1,cat[('Продукты','expense')],None,'Покупки'),
        ('2026-11-05','expense',35000,acc1,cat[('Транспорт','expense')],None,''),
        ('2026-11-08','income',120000,acc1,cat[('Подработка','income')],None,''),
        ('2026-11-10','expense',49000,acc1,cat[('Развлечения','expense')],None,''),
        ('2026-11-12','transfer',200000,acc1,None,acc2,'Пополнение накоплений'),
        ('2026-11-15','expense',78000,acc1,cat[('Продукты','expense')],None,''),
        ('2026-11-18','income',50000,acc1,cat[('Подарки','income')],None,''),
        ('2026-11-20','expense',25000,acc1,cat[('Транспорт','expense')],None,''),
        ('2026-11-25','expense',60000,acc1,cat[('Продукты','expense')],None,''),
        ('2026-12-01','income',850000,acc1,cat[('Зарплата','income')],None,''),
        ('2026-12-02','expense',145000,acc1,cat[('Продукты','expense')],None,''),
        ('2026-12-04','expense',40000,acc1,cat[('Транспорт','expense')],None,''),
        ('2026-12-06','income',90000,acc1,cat[('Подработка','income')],None,''),
        ('2026-12-08','expense',65000,acc1,cat[('Развлечения','expense')],None,''),
        ('2026-12-10','transfer',150000,acc1,None,acc2,'Перевод на накопительный'),
        ('2026-12-11','expense',82000,acc1,cat[('Продукты','expense')],None,''),
        ('2026-12-12','income',30000,acc1,cat[('Подарки','income')],None,''),
        ('2026-12-14','expense',28000,acc1,cat[('Транспорт','expense')],None,''),
        ('2026-12-16','expense',55000,acc1,cat[('Продукты','expense')],None,'')]
    db.executemany('''INSERT INTO operations(operation_date,type,amount,account_id,category_id,target_account_id,comment)
                      VALUES (?,?,?,?,?,?,?)''', sample)
    db.executemany('INSERT INTO goals(name,target_amount,saved_amount,deadline) VALUES (?,?,?,?)',
                   [('Ноутбук',12000000,3500000,'2027-06-01'),('Путешествие',6000000,1800000,'2027-08-15')])
    db.commit()
    print('Добавлены учебные демонстрационные данные.')


if __name__ == '__main__':
    with app.app_context():
        init_db()
    app.run(host='127.0.0.1', port=5000, debug=True)
