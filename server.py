#!/usr/bin/env python3
"""Local-first SQLite dashboard; writes allowed only from loopback."""
import argparse, json, os, sqlite3, threading, ipaddress, math, secrets, hashlib, hmac, getpass, time, re
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
ROOT=Path(__file__).resolve().parent
DB=ROOT/'data'/'finance.sqlite3'
LOCK=threading.RLock()
MAX_BYTES=5_000_000
AUTH_SESSION_SECONDS=60*60*24*30
LOGIN_WINDOW_SECONDS=60*15
LOGIN_ATTEMPT_LIMIT=5
LOGIN_ATTEMPTS={}
# Deliberately fixed historical adjustment. It is appended on every read rather
# than stored in SQLite, so imports, restores, and clear operations cannot alter it.
WEBULL_ADJUSTMENT={'date':'2026-08-18','account':'w','action':'adjustment','kind':'BALANCE','symbol':'WEBULL','expiry':'','strike':'','amount':-1037.00}

def now():return datetime.now(timezone.utc).isoformat()
def connect():
    c=sqlite3.connect(DB,timeout=15)
    c.execute('PRAGMA journal_mode=WAL')
    c.execute('CREATE TABLE IF NOT EXISTS transactions (position INTEGER PRIMARY KEY, date TEXT NOT NULL, account TEXT NOT NULL, action TEXT NOT NULL, kind TEXT NOT NULL, symbol TEXT NOT NULL, expiry TEXT NOT NULL, strike TEXT NOT NULL, quantity INTEGER NOT NULL DEFAULT 1, amount REAL NOT NULL)')
    if 'quantity' not in {row[1] for row in c.execute('PRAGMA table_info(transactions)')}:
        c.execute('ALTER TABLE transactions ADD COLUMN quantity INTEGER NOT NULL DEFAULT 1')
    c.execute('CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY,value TEXT NOT NULL)')
    c.execute('CREATE TABLE IF NOT EXISTS income_inputs (period TEXT NOT NULL, account TEXT NOT NULL, field TEXT NOT NULL, amount REAL NOT NULL, PRIMARY KEY (period,account,field))')
    c.execute('CREATE TABLE IF NOT EXISTS occasion_spending_adjustments (period TEXT NOT NULL, tag TEXT NOT NULL, amount REAL NOT NULL, PRIMARY KEY (period,tag))')
    c.execute('CREATE TABLE IF NOT EXISTS income_tracker_entries (id TEXT PRIMARY KEY, category TEXT NOT NULL, description TEXT NOT NULL, amount REAL NOT NULL, date TEXT NOT NULL, tag TEXT NOT NULL DEFAULT \'\', source TEXT NOT NULL DEFAULT \'\')')
    if 'tag' not in {row[1] for row in c.execute('PRAGMA table_info(income_tracker_entries)')}:
        c.execute("ALTER TABLE income_tracker_entries ADD COLUMN tag TEXT NOT NULL DEFAULT ''")
    if 'source' not in {row[1] for row in c.execute('PRAGMA table_info(income_tracker_entries)')}:
        c.execute("ALTER TABLE income_tracker_entries ADD COLUMN source TEXT NOT NULL DEFAULT ''")
    if 'budget_amount' not in {row[1] for row in c.execute('PRAGMA table_info(income_tracker_entries)')}:
        c.execute('ALTER TABLE income_tracker_entries ADD COLUMN budget_amount REAL')
    if 'resolved' not in {row[1] for row in c.execute('PRAGMA table_info(income_tracker_entries)')}:
        c.execute('ALTER TABLE income_tracker_entries ADD COLUMN resolved INTEGER NOT NULL DEFAULT 0')
    if 'tag_allocations' not in {row[1] for row in c.execute('PRAGMA table_info(income_tracker_entries)')}:
        c.execute('ALTER TABLE income_tracker_entries ADD COLUMN tag_allocations TEXT')
    c.execute('CREATE TABLE IF NOT EXISTS income_tracker_subscriptions (id TEXT PRIMARY KEY, cadence TEXT NOT NULL, description TEXT NOT NULL, amount REAL NOT NULL, due_date TEXT NOT NULL)')
    c.execute('CREATE TABLE IF NOT EXISTS net_worth_snapshots (record_date TEXT PRIMARY KEY, values_json TEXT NOT NULL, updated_at TEXT NOT NULL, hysa_adjustment_json TEXT)')
    if 'hysa_adjustment_json' not in {row[1] for row in c.execute('PRAGMA table_info(net_worth_snapshots)')}:
        c.execute('ALTER TABLE net_worth_snapshots ADD COLUMN hysa_adjustment_json TEXT')
    c.execute('CREATE TABLE IF NOT EXISTS trading_workspace_settings (name TEXT PRIMARY KEY, amount REAL NOT NULL, updated_at TEXT NOT NULL)')
    c.execute('CREATE TABLE IF NOT EXISTS trading_workspace_adjustments (id INTEGER PRIMARY KEY AUTOINCREMENT, previous_amount REAL NOT NULL, updated_amount REAL NOT NULL, difference REAL NOT NULL, modified_at TEXT NOT NULL)')
    c.execute('CREATE TABLE IF NOT EXISTS owner_auth (id INTEGER PRIMARY KEY CHECK(id=1), salt BLOB NOT NULL, password_hash BLOB NOT NULL)')
    c.execute('CREATE TABLE IF NOT EXISTS auth_sessions (token_hash BLOB PRIMARY KEY, csrf_hash BLOB NOT NULL, expires_at INTEGER NOT NULL, created_at TEXT NOT NULL)')
    return c

def password_hash(password,salt):
    return hashlib.scrypt(password.encode('utf-8'),salt=salt,n=2**15,r=8,p=1,dklen=32,maxmem=128*1024*1024)

def set_owner_password(password):
    if not isinstance(password,str) or len(password)<14:raise ValueError('Use a password with at least 14 characters')
    salt=secrets.token_bytes(16)
    with LOCK,connect() as c:
        c.execute('INSERT OR REPLACE INTO owner_auth(id,salt,password_hash) VALUES (1,?,?)',(salt,password_hash(password,salt)))
        c.execute('DELETE FROM auth_sessions')

def owner_password_is_configured():
    with LOCK,connect() as c:return c.execute('SELECT 1 FROM owner_auth WHERE id=1').fetchone() is not None

def validate(rows):
    if not isinstance(rows,list) or len(rows)>100000:raise ValueError('Invalid transaction list')
    for x in rows:
        if not isinstance(x,dict) or not all(k in x for k in ('date','account','action','kind','symbol','expiry','strike','amount')):raise ValueError('Invalid transaction')
        if x['account'] not in ('i','r') or x['action'] not in ('buy','sell') or x['kind'] not in ('PUT','CALL'):raise ValueError('Invalid transaction attributes')
        if not isinstance(x['amount'],(int,float)) or not -1e9<float(x['amount'])<1e9:raise ValueError('Invalid amount')
        if 'quantity' in x and (not isinstance(x['quantity'],int) or isinstance(x['quantity'],bool) or not 0<x['quantity']<=100000):raise ValueError('Invalid contract quantity')
        if not isinstance(x['date'],str) or len(x['date'])!=10:raise ValueError('Invalid date')
        datetime.strptime(x['date'],'%Y-%m-%d')
        if any(not isinstance(x[k],str) or len(x[k])>80 for k in ('symbol','expiry','strike')):raise ValueError('Invalid contract')

def read_state(c):
    entries=[dict(zip(('date','account','action','kind','symbol','expiry','strike','quantity','amount'),r)) for r in c.execute('SELECT date,account,action,kind,symbol,expiry,strike,quantity,amount FROM transactions ORDER BY position')]
    entries.append(WEBULL_ADJUSTMENT.copy())
    meta=dict(c.execute('SELECT name,value FROM meta'))
    return {'entries':entries,'revision':int(meta.get('revision','0')),'updated_at':meta.get('updated_at')}

def write_state(c,entries,revision):
    c.execute('DELETE FROM transactions')
    c.executemany('INSERT INTO transactions(position,date,account,action,kind,symbol,expiry,strike,quantity,amount) VALUES (?,?,?,?,?,?,?,?,?,?)',[(i,x['date'],x['account'],x['action'],x['kind'],x['symbol'],x['expiry'],x['strike'],x.get('quantity',1),x['amount']) for i,x in enumerate(entries)])
    c.execute("INSERT OR REPLACE INTO meta(name,value) VALUES ('revision',?)",(str(revision),))
    c.execute("INSERT OR REPLACE INTO meta(name,value) VALUES ('updated_at',?)",(now(),))

def read_income_inputs(c):
    values={}
    for period,account,field,amount in c.execute('SELECT period,account,field,amount FROM income_inputs ORDER BY period,account,field'):
        values.setdefault(period,{}).setdefault(account,{})[field]=amount
    return {'values':values}

def validate_income_inputs(data):
    if not isinstance(data,dict) or not isinstance(data.get('period'),str) or not isinstance(data.get('rows'),dict):raise ValueError('Invalid income input data')
    datetime.strptime(data['period'],'%Y-%m')
    if len(data['rows'])>20:raise ValueError('Too many income rows')
    accounts={'Net Income','GAS','Net checking','Subscription','NET HYSA','Gross HYSA','RothIRA','Mom','Holiday',"Mother's Day","Father's Day",'Halloween','Mellisa bday','Dulce bday','Mom birthday budget','Dad birthday budget','Meghan birthday budget','Julia birthday budget'}
    fields={'planned_first','actual_first','planned_second','actual_second'}
    for account,row in data['rows'].items():
        if account not in accounts or not isinstance(row,dict) or len(row)>len(fields):raise ValueError('Invalid income row')
        for field,amount in row.items():
            if field not in fields or not isinstance(amount,(int,float)) or not -1e9<float(amount)<1e9:raise ValueError('Invalid income amount')

def write_income_inputs(c,data):
    c.execute('DELETE FROM income_inputs WHERE period=?',(data['period'],))
    c.executemany('INSERT INTO income_inputs(period,account,field,amount) VALUES (?,?,?,?)',[(data['period'],account,field,amount) for account,row in data['rows'].items() for field,amount in row.items()])

OCCASION_TAGS={'Holiday',"Mother's Day","Father's Day",'Halloween','Dad birthday','Meghan birthday','Julia birthday','Mom birthday','Dulce birthday','Mellisa birthday'}

def read_occasion_spending(c):
    return {'adjustments':[dict(zip(('period','tag','amount'),row)) for row in c.execute(
        'SELECT period,tag,amount FROM occasion_spending_adjustments ORDER BY period,tag')]}

def write_occasion_spending(c,data):
    if not isinstance(data,dict) or set(data)!={'period','tag','amount'}:
        raise ValueError('Invalid occasion spending adjustment')
    period,tag,amount=data['period'],data['tag'],data['amount']
    if not isinstance(period,str) or not re.fullmatch(r'\d{4}-\d{2}',period):
        raise ValueError('Select a valid spending month')
    datetime.strptime(period,'%Y-%m')
    if not isinstance(tag,str) or tag not in OCCASION_TAGS:
        raise ValueError('Select a valid occasion')
    if isinstance(amount,bool) or not isinstance(amount,(int,float)) or not 0<=amount<1e9 or abs(amount*100-round(amount*100))>0.0001:
        raise ValueError('Enter a non-negative amount in dollars and cents')
    if amount==0:
        c.execute('DELETE FROM occasion_spending_adjustments WHERE period=? AND tag=?',(period,tag))
    else:
        c.execute('INSERT OR REPLACE INTO occasion_spending_adjustments(period,tag,amount) VALUES (?,?,?)',(period,tag,round(amount,2)))
    return read_occasion_spending(c)

def read_income_tracker(c):
    entries=[dict(zip(('id','category','description','amount','date','tag','source','budget_amount','resolved','tag_allocations'),(*row[:-2],bool(row[-2]),json.loads(row[-1]) if row[-1] else None))) for row in c.execute('SELECT id,category,description,amount,date,tag,source,budget_amount,resolved,tag_allocations FROM income_tracker_entries ORDER BY date DESC,id DESC')]
    subscriptions=[dict(zip(('id','cadence','description','amount','due_date'),row)) for row in c.execute('SELECT id,cadence,description,amount,due_date FROM income_tracker_subscriptions ORDER BY due_date,id')]
    return {'entries':entries,'subscriptions':subscriptions}

def validate_income_tracker(data):
    if not isinstance(data,dict) or not isinstance(data.get('entries'),list) or not isinstance(data.get('subscriptions'),list):raise ValueError('Invalid income tracker data')
    if len(data['entries'])>10000 or len(data['subscriptions'])>1000:raise ValueError('Too many income tracker records')
    categories={'WTDC','Gift','Trading Payout','Other','Spent','GasBonus'}
    ids=set(); gas_bonus_months=set()
    for entry in data['entries']:
        if not isinstance(entry,dict) or not {'id','category','description','amount','date'}<=set(entry)<= {'id','category','description','amount','date','tag','source','budget_amount','resolved','tag_allocations'}:raise ValueError('Invalid income entry')
        if not isinstance(entry['id'],str) or not entry['id'] or len(entry['id'])>80 or entry['id'] in ids:raise ValueError('Invalid income entry ID')
        ids.add(entry['id'])
        if entry['category'] not in categories or not isinstance(entry['description'],str) or len(entry['description'])>200:raise ValueError('Invalid income entry details')
        allowed_tags={'','Mom','Day Trading','Gas','Holiday',"Mother's Day","Father's Day",'Halloween','Dad birthday','Meghan birthday','Julia birthday','Mom birthday','Dulce birthday','Mellisa birthday'}
        if entry.get('tag','') not in allowed_tags:raise ValueError('Invalid income entry tag')
        if not isinstance(entry.get('source',''),str) or len(entry.get('source',''))>80:raise ValueError('Invalid payment source')
        if entry['category']=='Spent' and not entry['description'].strip():raise ValueError('A spending description is required')
        if not isinstance(entry['amount'],(int,float)) or not 0<=float(entry['amount'])<1e9:raise ValueError('Invalid income entry amount')
        if entry.get('budget_amount') is not None and (not isinstance(entry['budget_amount'],(int,float)) or not 0<=float(entry['budget_amount'])<1e9):raise ValueError('Invalid budget amount')
        allocations=entry.get('tag_allocations')
        if allocations is not None:
            if not isinstance(allocations,dict) or len(allocations)<2 or set(allocations)- (allowed_tags-{''}) or entry.get('tag') not in allocations:
                raise ValueError('Invalid expense tags')
            if any(not isinstance(value,(int,float)) or isinstance(value,bool) or not 0<=value<1e9 or abs(value*100-round(value*100))>0.0001 for value in allocations.values()):
                raise ValueError('Invalid tag allocation')
            if sum(round(value*100) for value in allocations.values())>round(entry['amount']*100):
                raise ValueError('Tag allocations cannot exceed the purchase amount')
        if not isinstance(entry.get('resolved',False),bool):raise ValueError('Invalid resolved status')
        if not isinstance(entry['date'],str) or len(entry['date'])!=10:raise ValueError('Invalid income entry date')
        datetime.strptime(entry['date'],'%Y-%m-%d')
        if entry['category']=='GasBonus':
            month=entry['date'][:7]
            if month in gas_bonus_months:raise ValueError('Only one GasBonus entry is allowed per month')
            gas_bonus_months.add(month)
    ids=set()
    for subscription in data['subscriptions']:
        if not isinstance(subscription,dict) or set(subscription)!={'id','cadence','description','amount','due_date'}:raise ValueError('Invalid subscription')
        if not isinstance(subscription['id'],str) or not subscription['id'] or len(subscription['id'])>80 or subscription['id'] in ids:raise ValueError('Invalid subscription ID')
        ids.add(subscription['id'])
        if subscription['cadence'] not in {'Monthly','Yearly'} or not isinstance(subscription['description'],str) or not subscription['description'].strip() or len(subscription['description'])>200:raise ValueError('Invalid subscription details')
        if not isinstance(subscription['amount'],(int,float)) or not 0<=float(subscription['amount'])<1e9:raise ValueError('Invalid subscription amount')
        if not isinstance(subscription['due_date'],str) or len(subscription['due_date'])!=10:raise ValueError('Invalid subscription due date')
        datetime.strptime(subscription['due_date'],'%Y-%m-%d')

def write_income_tracker(c,data):
    c.execute('DELETE FROM income_tracker_entries')
    c.execute('DELETE FROM income_tracker_subscriptions')
    c.executemany('INSERT INTO income_tracker_entries(id,category,description,amount,date,tag,source,budget_amount,resolved,tag_allocations) VALUES (?,?,?,?,?,?,?,?,?,?)',[(x['id'],x['category'],x['description'],x['amount'],x['date'],x.get('tag',''),x.get('source',''),x.get('budget_amount'),x.get('resolved',False),json.dumps(x['tag_allocations']) if x.get('tag_allocations') is not None else None) for x in data['entries']])
    c.executemany('INSERT INTO income_tracker_subscriptions(id,cadence,description,amount,due_date) VALUES (?,?,?,?,?)',[(x['id'],x['cadence'],x['description'],x['amount'],x['due_date']) for x in data['subscriptions']])

NET_WORTH_ACCOUNTS={'boa_checking','amex_checking','hysa','rothira','brokerage','webull_day_trading','net_worth'}
NET_WORTH_FIELDS={'cash','cash_invested','appreciation','total_evaluation'}
def read_net_worth(c,record_date=None,month=None):
    if record_date:
        row=c.execute('SELECT record_date,values_json,updated_at,hysa_adjustment_json FROM net_worth_snapshots WHERE record_date=?',(record_date,)).fetchone()
    elif month:
        start=datetime.strptime(month,'%Y-%m')
        end=datetime(start.year+1,1,1) if start.month==12 else datetime(start.year,start.month+1,1)
        row=c.execute('SELECT record_date,values_json,updated_at,hysa_adjustment_json FROM net_worth_snapshots WHERE record_date>=? AND record_date<? ORDER BY record_date DESC LIMIT 1',(start.strftime('%Y-%m-%d'),end.strftime('%Y-%m-%d'))).fetchone()
    else:
        row=c.execute('SELECT record_date,values_json,updated_at,hysa_adjustment_json FROM net_worth_snapshots ORDER BY record_date DESC LIMIT 1').fetchone()
    snapshot_dates=[record[0] for record in c.execute('SELECT record_date FROM net_worth_snapshots ORDER BY record_date')]
    result={'snapshot_dates':snapshot_dates}
    result['snapshot']=None if not row else {'date':row[0],'values':json.loads(row[1]),'updated_at':row[2],
                                                'hysa_adjustment':json.loads(row[3]) if row[3] else None}
    return result
def validate_net_worth(data):
    if not isinstance(data,dict) or set(data)!={'date','values'} or not isinstance(data['date'],str) or not isinstance(data['values'],dict):raise ValueError('Invalid net worth snapshot')
    datetime.strptime(data['date'],'%Y-%m-%d')
    if set(data['values'])-NET_WORTH_ACCOUNTS:raise ValueError('Invalid net worth account')
    for account,values in data['values'].items():
        if not isinstance(values,dict) or set(values)-NET_WORTH_FIELDS:raise ValueError('Invalid net worth value')
        for value in values.values():
            if value is not None and (not isinstance(value,(int,float)) or not -1e9<float(value)<1e9):raise ValueError('Invalid net worth amount')
# Keep these statement dates aligned with the Itemized Table's card cycles.
CAPITAL_ONE_CYCLE_OVERRIDES = {
    '2026-10': ('2026-10-09', '2026-11-07'),
    '2026-11': ('2026-11-08', '2026-12-08')
}

def card_cycle_for_month(month_index, source):
    year, month = divmod(month_index, 12)
    period = f'{year:04d}-{month + 1:02d}'
    next_year, next_month = divmod(month_index + 1, 12)
    previous_year, previous_month = divmod(month_index - 1, 12)
    previous_period = f'{previous_year:04d}-{previous_month + 1:02d}'
    if source == 'CapitalOne' and period in CAPITAL_ONE_CYCLE_OVERRIDES:
        return CAPITAL_ONE_CYCLE_OVERRIDES[period]
    closing_day = 8 if source == 'CapitalOne' else 5
    previous_override = CAPITAL_ONE_CYCLE_OVERRIDES.get(previous_period) if source == 'CapitalOne' else None
    start_day = int(previous_override[1][-2:]) + 1 if previous_override else closing_day + 1
    return (f'{period}-{start_day:02d}', f'{next_year:04d}-{next_month + 1:02d}-{closing_day:02d}')

def subscription_budget(subscription, entries, period):
    def key(value):
        return re.sub(r'[^a-z0-9]', '', value.lower())
    merchant = key(re.sub(r'\s*\([^)]*\)', '', subscription['description']))
    start = subscription['due_date'][:7]
    matching = [entry for entry in entries if entry['category'] == 'Spent'
                and start <= entry['date'][:7] <= period
                and len(merchant) > 2 and merchant in key(entry['description'])]
    latest = max(matching, key=lambda entry: (entry['date'], entry['budget_amount'] is not None, entry['amount']), default=None)
    if latest is not None and latest['budget_amount'] is not None:
        return latest['budget_amount']
    return 10 if key(subscription['description']) == 'chatgpt' else subscription['amount']

# HYSA reserves are calculated from saved inputs at the snapshot date.
def hysa_adjustment(c, record_date):
    date = datetime.strptime(record_date, '%Y-%m-%d')
    month_index = date.year * 12 + date.month - 1
    first_index = month_index - (2 if date.day == 1 else 1)
    first_year, first_month = divmod(first_index, 12)
    first_date = f'{first_year:04d}-{first_month + 1:02d}-01'
    period = record_date[:7]

    def cents(value):
        return math.floor(float(value or 0) * 100 + .5)

    def tag_cents(entry, tag):
        if entry['tag_allocations'] is not None:
            return cents(entry['tag_allocations'].get(tag))
        if entry['tag'] == tag:
            return max(0, cents(entry['amount']) - cents(entry['budget_amount']))
        return 0

    tracker = read_income_tracker(c)
    entries = [entry for entry in tracker['entries']
               if entry['category'] == 'Spent' and entry['date'] <= record_date]
    monthly = {}
    cycles = {}
    for index in range(first_index, month_index + 1):
        year, month = divmod(index, 12)
        month_key = f'{year:04d}-{month + 1:02d}'
        monthly[month_key] = {'credit_spent': 0, 'mom_reimbursements': 0}
        for source in ('CapitalOne', 'Chase'):
            cycles.setdefault(source, []).append((month_key, *card_cycle_for_month(index, source)))
    for entry in entries:
        if entry['source'] in cycles:
            for month_key, start, end in cycles[entry['source']]:
                if start <= entry['date'] <= end:
                    monthly[month_key]['credit_spent'] += cents(entry['amount'])
                    monthly[month_key]['mom_reimbursements'] += tag_cents(entry, 'Mom')
                    break
        elif entry['date'] >= first_date:
            monthly[entry['date'][:7]]['mom_reimbursements'] += tag_cents(entry, 'Mom')
    credit = sum(row['credit_spent'] for row in monthly.values())
    mom = sum(row['mom_reimbursements'] for row in monthly.values())
    income = read_income_inputs(c)['values']
    manual_spending=read_occasion_spending(c)['adjustments']

    def actual(month, account):
        row = income.get(month, {}).get(account, {})
        return sum(cents(row.get(field)) for field in ('actual_first', 'actual_second'))

    spending = max(0, actual(period, 'Net checking'))
    gas = max(0, actual(period, 'GAS'))
    subscriptions = sum(cents(subscription_budget(subscription, tracker['entries'], period)) for subscription in tracker['subscriptions']
                        if subscription['cadence'] == 'Monthly' and subscription['due_date'][:7] <= period)
    # Income Input funding periods are calendar months, separate from the
    # spending months. Each recorded budget is released after its event month.
    funds = [
        ('Holiday', 'Holiday', 8, 11, 12),
        ("Mother's Day", "Mother's Day", 3, 5, 5),
        ("Father's Day", "Father's Day", 4, 6, 6),
        ('Halloween', 'Halloween', 8, 10, 10),
        ('Dad birthday budget', 'Dad birthday', 2, 2, 3),
        ('Meghan birthday budget', 'Meghan birthday', 2, 2, 3),
        ('Julia birthday budget', 'Julia birthday', 5, 5, 6),
        ('Mom birthday budget', 'Mom birthday', 7, 7, 8),
        ('Dulce bday', 'Dulce birthday', 8, 8, 9),
        ('Mellisa bday', 'Mellisa birthday', 10, 10, 11)
    ]
    occasion_reserves = {}
    for account, tag, start_month, end_month, close_month in funds:
        start = f'{date.year:04d}-{start_month:02d}'
        end = min(period, f'{date.year:04d}-{end_month:02d}')
        if not start_month <= date.month <= close_month:
            occasion_reserves[tag] = 0
            continue
        saved = sum(actual(month, account) for month in income if start <= month <= end)
        # Reserve only the unspent portion of the recorded budget. Purchases
        # already reduce available cash directly or through credit obligations.
        spent = sum(tag_cents(entry, tag) for entry in entries if entry['date'] >= start + '-01')
        spent += sum(cents(row['amount']) for row in manual_spending if row['tag']==tag and start<=row['period']<=period)
        occasion_reserves[tag] = max(0, saved - spent) / 100
    occasions = sum(cents(value) for value in occasion_reserves.values())
    deduction = credit - mom + spending + gas + subscriptions + occasions
    return {'date': record_date, 'first_unpaid_month': first_date[:7], 'credit_basis': 'billing_cycles',
            'credit_spent': credit / 100, 'mom_reimbursements': mom / 100,
            'monthly': {month: {key: value / 100 for key, value in row.items()}
                        for month, row in monthly.items()},
            'spending_budget': spending / 100, 'gas_budget': gas / 100,
            'subscription_budget': subscriptions / 100, 'occasion_funds': occasion_reserves,
            'occasion_total': occasions / 100, 'total_deductions': deduction / 100}

def write_net_worth(c,data):
    values = data['values']
    hysa = values.get('hysa', {})
    adjustment = None
    if hysa.get('cash') is not None:
        adjustment = hysa_adjustment(c, data['date'])
        hysa['total_evaluation'] = round(hysa['cash'] - adjustment['total_deductions'], 2)
        total = hysa['total_evaluation'] + (values.get('amex_checking', {}).get('cash') or 0)
        for account in ('rothira', 'brokerage'):
            total += sum(values.get(account, {}).get(field) or 0 for field in ('cash', 'cash_invested', 'appreciation'))
        values.setdefault('net_worth', {})['total_evaluation'] = round(total, 2)
    c.execute('''INSERT INTO net_worth_snapshots(record_date,values_json,updated_at,hysa_adjustment_json)
                 VALUES (?,?,?,?) ON CONFLICT(record_date) DO UPDATE SET
                 values_json=excluded.values_json,updated_at=excluded.updated_at,
                 hysa_adjustment_json=excluded.hysa_adjustment_json''',
              (data['date'], json.dumps(values, separators=(',', ':')), now(),
               json.dumps(adjustment, separators=(',', ':')) if adjustment else None))

def workspace_state(c):
    row=c.execute("SELECT amount,updated_at FROM trading_workspace_settings WHERE name='hysa_deposit'").fetchone()
    history=[dict(zip(('previous_amount','updated_amount','difference','modified_at'),record)) for record in c.execute('SELECT previous_amount,updated_amount,difference,modified_at FROM trading_workspace_adjustments ORDER BY id DESC')]
    day_trading_expenses=sum(json.loads(allocations).get('Day Trading',0) if allocations else max(0,amount-(budget_amount or 0)) if tag=='Day Trading' else 0
        for amount,tag,allocations,budget_amount in c.execute("SELECT amount,tag,tag_allocations,budget_amount FROM income_tracker_entries WHERE category='Spent'"))
    return {'hysa_deposit_amount':row[0] if row else 0,'updated_at':row[1] if row else None,'adjustment_history':history,'day_trading_expenses':day_trading_expenses}

def validate_workspace_amount(amount):
    if not isinstance(amount,(int,float)) or isinstance(amount,bool) or not math.isfinite(amount) or not 0<=float(amount)<1e9:raise ValueError('HYSA deposit must be a valid non-negative amount')

def update_workspace_deposit(c,amount,action):
    validate_workspace_amount(amount)
    if action not in ('deposit','withdraw'):raise ValueError('Invalid HYSA adjustment type')
    current=workspace_state(c)['hysa_deposit_amount']
    amount=round(float(amount),2)
    if amount<=0:raise ValueError('Enter an amount greater than zero')
    updated=round(current+amount if action=='deposit' else current-amount,2)
    if updated<0:raise ValueError('Withdrawal cannot exceed the saved HYSA balance')
    if updated!=current:
        timestamp=now()
        c.execute("INSERT OR REPLACE INTO trading_workspace_settings(name,amount,updated_at) VALUES ('hysa_deposit',?,?)",(updated,timestamp))
        c.execute('INSERT INTO trading_workspace_adjustments(previous_amount,updated_amount,difference,modified_at) VALUES (?,?,?,?)',(current,updated,round(updated-current,2),timestamp))
    return workspace_state(c)

def restore_workspace(c,data):
    if not isinstance(data,dict) or set(data)!={'hysa_deposit_amount','adjustment_history'}:raise ValueError('Invalid trading workspace backup')
    validate_workspace_amount(data['hysa_deposit_amount'])
    history=data['adjustment_history']
    if not isinstance(history,list) or len(history)>10000:raise ValueError('Invalid adjustment history')
    parsed=[]
    for item in history:
        if not isinstance(item,dict) or set(item)!={'previous_amount','updated_amount','difference','modified_at'}:raise ValueError('Invalid adjustment record')
        for field in ('previous_amount','updated_amount','difference'):validate_workspace_amount(abs(item[field]))
        if not isinstance(item['modified_at'],str) or len(item['modified_at'])>64:raise ValueError('Invalid adjustment timestamp')
        parsed.append((item['previous_amount'],item['updated_amount'],item['difference'],item['modified_at']))
    timestamp=now()
    c.execute("INSERT OR REPLACE INTO trading_workspace_settings(name,amount,updated_at) VALUES ('hysa_deposit',?,?)",(round(float(data['hysa_deposit_amount']),2),timestamp))
    c.execute('DELETE FROM trading_workspace_adjustments')
    c.executemany('INSERT INTO trading_workspace_adjustments(previous_amount,updated_amount,difference,modified_at) VALUES (?,?,?,?)',parsed[::-1])
    return workspace_state(c)

def clear_workspace_history(c):
    c.execute('DELETE FROM trading_workspace_adjustments')
    c.execute("DELETE FROM trading_workspace_settings WHERE name='hysa_deposit'")
    return workspace_state(c)

def initialize():
    DB.parent.mkdir(parents=True,exist_ok=True)
    with LOCK,connect() as c:
        if c.execute('SELECT COUNT(*) FROM meta').fetchone()[0]==0:
            # baseline.json is optional and intentionally ignored by Git so a
            # public clone never requires or publishes a private trade history.
            baseline=ROOT/'baseline.json'
            base=json.loads(baseline.read_text()) if baseline.exists() else []
            validate(base);write_state(c,base,1)

class Handler(SimpleHTTPRequestHandler):
    def __init__(self,*a,**kw):super().__init__(*a,directory=str(ROOT/'web'),**kw)
    def loopback(self):return self.server.admin and ipaddress.ip_address(self.client_address[0]).is_loopback
    def session(self):
        if self.loopback():return True
        try:token=SimpleCookie(self.headers.get('Cookie','')).get('__Host-finance_session')
        except Exception:return False
        if not token:return False
        digest=hashlib.sha256(token.value.encode()).digest()
        with LOCK,connect() as c:
            row=c.execute('SELECT expires_at FROM auth_sessions WHERE token_hash=?',(digest,)).fetchone()
            if not row or row[0]<int(time.time()):
                c.execute('DELETE FROM auth_sessions WHERE token_hash=?',(digest,))
                return False
        return True
    def protected(self):return self.loopback() or self.session()
    def can_edit(self):return self.loopback() or (not self.server.admin and self.session())
    def csrf_valid(self):
        if self.server.admin:return True
        token=self.headers.get('X-CSRF-Token','')
        try:cookie=SimpleCookie(self.headers.get('Cookie','')).get('__Host-finance_session')
        except Exception:cookie=None
        if not token or not cookie:return False
        with LOCK,connect() as c:row=c.execute('SELECT csrf_hash,expires_at FROM auth_sessions WHERE token_hash=?',(hashlib.sha256(cookie.value.encode()).digest(),)).fetchone()
        return bool(row and row[1]>=int(time.time()) and hmac.compare_digest(hashlib.sha256(token.encode()).digest(),row[0]))
    def send_json(self,status,obj,headers=()):
        raw=json.dumps(obj,separators=(',',':')).encode()
        self.send_response(status);self.send_header('Content-Type','application/json; charset=utf-8');self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Content-Length',str(len(raw)))
        for name,value in headers:self.send_header(name,value)
        self.end_headers();self.wfile.write(raw)
    def login_allowed(self):
        address=self.client_address[0];current=time.monotonic()
        attempts=[stamp for stamp in LOGIN_ATTEMPTS.get(address,[]) if current-stamp<LOGIN_WINDOW_SECONDS]
        LOGIN_ATTEMPTS[address]=attempts
        return len(attempts)<LOGIN_ATTEMPT_LIMIT
    def record_failed_login(self):LOGIN_ATTEMPTS.setdefault(self.client_address[0],[]).append(time.monotonic())
    def do_GET(self):
        path=urlsplit(self.path).path
        if path=='/api/auth/status':return self.send_json(200,{'authenticated':self.protected(),'password_configured':owner_password_is_configured()})
        if path=='/api/auth/csrf':
            if not self.protected():return self.send_json(401,{'error':'Sign in is required'})
            if self.loopback():return self.send_json(200,{'csrf_token':None})
            try:cookie=SimpleCookie(self.headers.get('Cookie','')).get('__Host-finance_session')
            except Exception:cookie=None
            if not cookie:return self.send_json(401,{'error':'Sign in is required'})
            csrf=secrets.token_urlsafe(32)
            with LOCK,connect() as c:c.execute('UPDATE auth_sessions SET csrf_hash=? WHERE token_hash=?',(hashlib.sha256(csrf.encode()).digest(),hashlib.sha256(cookie.value.encode()).digest()))
            return self.send_json(200,{'csrf_token':csrf})
        if not self.protected():
            if path.startswith('/api/'):return self.send_json(401,{'error':'Sign in is required'})
            if path!='/login.html':
                self.send_response(303);self.send_header('Location','/login.html');self.send_header('Cache-Control','no-store');self.end_headers();return
        if path=='/api/state':
            with LOCK,connect() as c:s=read_state(c)
            s['can_edit']=self.can_edit();return self.send_json(200,s)
        if path=='/api/income-inputs':
            with LOCK,connect() as c:return self.send_json(200,read_income_inputs(c))
        if path=='/api/occasion-spending':
            with LOCK,connect() as c:
                data=read_occasion_spending(c)
                data['can_edit']=self.can_edit()
                return self.send_json(200,data)
        if path=='/api/income-tracker':
            with LOCK,connect() as c:data=read_income_tracker(c)
            data['can_edit']=self.can_edit();return self.send_json(200,data)
        if path=='/api/net-worth':
            query=parse_qs(urlsplit(self.path).query)
            date=query.get('date',[None])[0]
            month=query.get('month',[None])[0]
            if date:datetime.strptime(date,'%Y-%m-%d')
            if month:datetime.strptime(month,'%Y-%m')
            with LOCK,connect() as c:
                data=read_net_worth(c,date,month)
                calculation_date=date or (data['snapshot'] or {}).get('date')
                if calculation_date:
                    data['hysa_adjustment']=hysa_adjustment(c,calculation_date)
            data['can_edit']=self.can_edit();return self.send_json(200,data)
        if path=='/api/trading-workspace':
            with LOCK,connect() as c:data=workspace_state(c)
            data['can_edit']=self.can_edit();return self.send_json(200,data)
        if path=='/api/health':return self.send_json(200,{'status':'ok'})
        return super().do_GET()
    def do_PUT(self):
        path=urlsplit(self.path).path
        if path not in ('/api/state','/api/income-inputs','/api/occasion-spending','/api/income-tracker','/api/net-worth','/api/trading-workspace','/api/trading-workspace/restore','/api/trading-workspace/history/clear'):return self.send_json(404,{'error':'Not found'})
        if not self.protected():return self.send_json(401,{'error':'Sign in is required'})
        if not self.csrf_valid():return self.send_json(403,{'error':'Invalid security token'})
        if not self.can_edit():return self.send_json(403,{'error':'Editing is not allowed from this connection'})
        try:
            length=int(self.headers.get('Content-Length','0'))
            if length<1 or length>MAX_BYTES:return self.send_json(413,{'error':'Invalid payload size'})
            data=json.loads(self.rfile.read(length))
            if path=='/api/income-inputs':
                validate_income_inputs(data)
                with LOCK,connect() as c:
                    write_income_inputs(c,data)
                    return self.send_json(200,{'updated_at':now()})
            if path=='/api/occasion-spending':
                with LOCK,connect() as c:
                    result=write_occasion_spending(c,data)
                    result['can_edit']=True
                    return self.send_json(200,result)
            if path=='/api/income-tracker':
                validate_income_tracker(data)
                with LOCK,connect() as c:
                    write_income_tracker(c,data)
                    return self.send_json(200,{'updated_at':now()})
            if path=='/api/net-worth':
                validate_net_worth(data)
                with LOCK,connect() as c:
                    write_net_worth(c,data)
                    return self.send_json(200,read_net_worth(c, data['date']))
            if path=='/api/trading-workspace':
                with LOCK,connect() as c:return self.send_json(200,update_workspace_deposit(c,data.get('amount'),data.get('action')))
            if path=='/api/trading-workspace/restore':
                with LOCK,connect() as c:return self.send_json(200,restore_workspace(c,data))
            if path=='/api/trading-workspace/history/clear':
                with LOCK,connect() as c:return self.send_json(200,clear_workspace_history(c))
            rows=data['entries'];validate(rows)
            with LOCK,connect() as c:
                current=read_state(c)['revision']
                if data.get('expected_revision')!=current:return self.send_json(409,{'error':'Revision conflict; refresh and retry','revision':current})
                write_state(c,rows,current+1)
                return self.send_json(200,{'revision':current+1,'updated_at':now()})
        except (ValueError,KeyError,TypeError,json.JSONDecodeError) as e:return self.send_json(400,{'error':str(e)})
    def do_POST(self):
        path=urlsplit(self.path).path
        if path=='/api/auth/login':
            if not self.login_allowed():return self.send_json(429,{'error':'Too many sign-in attempts. Try again in 15 minutes.'})
            try:
                length=int(self.headers.get('Content-Length','0'))
                if length<1 or length>10_000:raise ValueError('Invalid sign-in request')
                password=json.loads(self.rfile.read(length)).get('password','')
                with LOCK,connect() as c:row=c.execute('SELECT salt,password_hash FROM owner_auth WHERE id=1').fetchone()
                if not row or not isinstance(password,str) or not hmac.compare_digest(password_hash(password,row[0]),row[1]):
                    self.record_failed_login();return self.send_json(401,{'error':'Invalid password'})
                token=secrets.token_urlsafe(32);csrf=secrets.token_urlsafe(32);expires=int(time.time())+AUTH_SESSION_SECONDS
                with LOCK,connect() as c:
                    c.execute('DELETE FROM auth_sessions WHERE expires_at<?',(int(time.time()),))
                    c.execute('INSERT INTO auth_sessions(token_hash,csrf_hash,expires_at,created_at) VALUES (?,?,?,?)',(hashlib.sha256(token.encode()).digest(),hashlib.sha256(csrf.encode()).digest(),expires,now()))
                LOGIN_ATTEMPTS.pop(self.client_address[0],None)
                cookie=f'__Host-finance_session={token}; Path=/; Max-Age={AUTH_SESSION_SECONDS}; Secure; HttpOnly; SameSite=Strict'
                return self.send_json(200,{'csrf_token':csrf,'expires_at':expires},(('Set-Cookie',cookie),))
            except (ValueError,TypeError,json.JSONDecodeError):return self.send_json(400,{'error':'Invalid sign-in request'})
        if path=='/api/auth/logout':
            try:token=SimpleCookie(self.headers.get('Cookie','')).get('__Host-finance_session')
            except Exception:token=None
            if token:
                with LOCK,connect() as c:c.execute('DELETE FROM auth_sessions WHERE token_hash=?',(hashlib.sha256(token.value.encode()).digest(),))
            return self.send_json(200,{'ok':True},(('Set-Cookie','__Host-finance_session=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Strict'),))
        return self.send_json(405,{'error':'Method not allowed'})
    def do_DELETE(self):return self.send_json(405,{'error':'Method not allowed'})

def main():
    p=argparse.ArgumentParser();p.add_argument('--host',default='127.0.0.1',help='Bind to 127.0.0.1 (default) or your Tailscale IP');p.add_argument('--port',type=int,default=8765);p.add_argument('--phone-port',type=int,default=8766);p.add_argument('--set-owner-password',action='store_true',help='Set or replace the password required by the private phone dashboard');a=p.parse_args()
    initialize()
    if a.set_owner_password:
        first=getpass.getpass('New dashboard owner password (14+ characters): ')
        second=getpass.getpass('Confirm dashboard owner password: ')
        if first!=second:p.error('Passwords did not match')
        try:set_owner_password(first)
        except ValueError as error:p.error(str(error))
        print('Owner password saved. Existing phone sessions were signed out.',flush=True)
        return
    server=ThreadingHTTPServer((a.host,a.port),Handler);server.admin=True
    phone=ThreadingHTTPServer(('127.0.0.1',a.phone_port),Handler);phone.admin=False
    thread=threading.Thread(target=phone.serve_forever,daemon=True);thread.start()
    print(f'Mac admin: http://{a.host}:{a.port} | Phone authenticated proxy target: http://127.0.0.1:{a.phone_port} | Database: {DB}',flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close();phone.shutdown();phone.server_close()
if __name__=='__main__':main()
