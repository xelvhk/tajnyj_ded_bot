"""Persistent state for a single Secret Santa event."""
import secrets
import hashlib
import time
import os
from datetime import datetime, timezone
import sqlite3
from contextlib import contextmanager
from pathlib import Path

LOCAL_DB_PATH = Path(__file__).resolve().parent.parent / 'data' / 'santas.db'
DEFAULT_DB_PATH = Path('/data/santas.db') if Path('/data').is_dir() else LOCAL_DB_PATH
DB_PATH = Path(os.environ.get('SANTAS_DB_PATH', DEFAULT_DB_PATH))
SURPRISE_WISH = 'Хочу сюрприз'


@contextmanager
def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def start_record():
    with connect() as conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY, user_id INTEGER UNIQUE, username TEXT,
            santa_for INTEGER, gift TEXT)''')
        columns = {row[1] for row in conn.execute('PRAGMA table_info(users)')}
        if 'notification_pending' not in columns:
            conn.execute('ALTER TABLE users ADD COLUMN notification_pending INTEGER NOT NULL DEFAULT 0')
        conn.execute('''CREATE TABLE IF NOT EXISTS confirmations (
            admin_id INTEGER, action TEXT, token TEXT, snapshot TEXT,
            expires_at INTEGER, PRIMARY KEY (admin_id, action))''')
        conn.execute('''CREATE TABLE IF NOT EXISTS pair_history (
            giver_id INTEGER NOT NULL, recipient_id INTEGER NOT NULL,
            PRIMARY KEY (giver_id, recipient_id))''')
        conn.execute('''INSERT OR IGNORE INTO pair_history (giver_id, recipient_id)
            SELECT user_id, santa_for FROM users WHERE santa_for IS NOT NULL''')
        for archive_path in (DB_PATH.parent / 'archive').glob('santas-*.db'):
            with sqlite3.connect(f'file:{archive_path}?mode=ro', uri=True) as archive:
                try:
                    pairs = archive.execute('SELECT user_id, santa_for FROM users WHERE santa_for IS NOT NULL')
                    conn.executemany('INSERT OR IGNORE INTO pair_history VALUES (?, ?)', pairs)
                except sqlite3.DatabaseError:
                    continue


def snapshot(conn):
    rows = conn.execute('SELECT user_id, username, gift, santa_for FROM users ORDER BY user_id').fetchall()
    return hashlib.sha256(repr(rows).encode()).hexdigest()


def preview(admin_id, action):
    with connect() as conn:
        token = secrets.token_urlsafe(8)
        conn.execute('''INSERT OR REPLACE INTO confirmations VALUES (?, ?, ?, ?, ?)''',
                     (admin_id, action, token, snapshot(conn), int(time.time()) + 600))
        return token


def consume_confirmation(conn, admin_id, action, token):
    row = conn.execute('SELECT token, snapshot, expires_at FROM confirmations WHERE admin_id=? AND action=?',
                       (admin_id, action)).fetchone()
    if not row or row[0] != token or row[1] != snapshot(conn) or row[2] < time.time():
        return False
    conn.execute('DELETE FROM confirmations WHERE admin_id=? AND action=?', (admin_id, action))
    return True


def register(user_id, name):
    with connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        if conn.execute('SELECT 1 FROM users WHERE user_id=?', (user_id,)).fetchone():
            return 'existing'
        if conn.execute('SELECT 1 FROM users WHERE santa_for IS NOT NULL').fetchone():
            return 'closed'
        conn.execute('INSERT INTO users (user_id, username) VALUES (?, ?)', (user_id, name))
        return 'registered'


def save_gift(user_id, gift):
    with connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        if conn.execute('SELECT 1 FROM users WHERE santa_for IS NOT NULL').fetchone():
            return False
        return conn.execute('UPDATE users SET gift=? WHERE user_id=?', (gift, user_id)).rowcount > 0


def status():
    with connect() as conn:
        return conn.execute('SELECT COUNT(*), COUNT(gift), COUNT(santa_for) FROM users').fetchone()


def assignment(user_id):
    with connect() as conn:
        return conn.execute('''SELECT u.gift, r.username, r.gift FROM users u
            LEFT JOIN users r ON r.user_id = u.santa_for WHERE u.user_id=?''', (user_id,)).fetchone()


def choose_pairs(conn, ids):
    previous = set(conn.execute('SELECT giver_id, recipient_id FROM pair_history'))
    rng = secrets.SystemRandom()
    rng.shuffle(ids)
    options = {}
    for giver in ids:
        options[giver] = [recipient for recipient in ids
                          if giver != recipient and (giver, recipient) not in previous]
        rng.shuffle(options[giver])
    recipient_to_giver = {}

    def match(giver, seen):
        for recipient in options[giver]:
            if recipient in seen:
                continue
            seen.add(recipient)
            if recipient not in recipient_to_giver or match(recipient_to_giver[recipient], seen):
                recipient_to_giver[recipient] = giver
                return True
        return False

    if any(not match(giver, set()) for giver in ids):
        return None
    return {giver: recipient for recipient, giver in recipient_to_giver.items()}


def draw(admin_id, token):
    with connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        if not consume_confirmation(conn, admin_id, 'draw', token):
            return []
        if conn.execute('SELECT 1 FROM users WHERE santa_for IS NOT NULL').fetchone():
            return []
        ids = [row[0] for row in conn.execute('SELECT user_id FROM users')]
        if len(ids) < 2:
            return []
        pairs = choose_pairs(conn, ids)
        if pairs is None:
            return []
        conn.execute('UPDATE users SET gift=? WHERE gift IS NULL', (SURPRISE_WISH,))
        conn.executemany('UPDATE users SET santa_for=? WHERE user_id=?',
                         [(recipient, giver) for giver, recipient in pairs.items()])
        conn.execute('''INSERT OR IGNORE INTO pair_history (giver_id, recipient_id)
            SELECT user_id, santa_for FROM users WHERE santa_for IS NOT NULL''')
        conn.execute('UPDATE users SET notification_pending=1 WHERE santa_for IS NOT NULL')
        return ids


def redraw(admin_id, token):
    with connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        if not consume_confirmation(conn, admin_id, 'redraw', token):
            return []
        ids = [row[0] for row in conn.execute('SELECT user_id FROM users')]
        if len(ids) < 2 or not conn.execute('SELECT 1 FROM users WHERE santa_for IS NOT NULL').fetchone():
            return []
        pairs = choose_pairs(conn, ids)
        if pairs is None:
            return []
        conn.execute('UPDATE users SET gift=? WHERE gift IS NULL', (SURPRISE_WISH,))
        conn.executemany('UPDATE users SET santa_for=? WHERE user_id=?',
                         [(recipient, giver) for giver, recipient in pairs.items()])
        conn.executemany('INSERT OR IGNORE INTO pair_history VALUES (?, ?)',
                         pairs.items())
        conn.execute('UPDATE users SET notification_pending=1')
        return ids


def assigned_ids():
    with connect() as conn:
        return [row[0] for row in conn.execute('SELECT user_id FROM users WHERE notification_pending=1')]


def mark_notified(user_id):
    with connect() as conn:
        conn.execute('UPDATE users SET notification_pending=0 WHERE user_id=?', (user_id,))


def new_game(admin_id, token):
    """Archive the current event database and clear it for a new event."""
    with connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        if not consume_confirmation(conn, admin_id, 'new_game', token):
            return None
        count = conn.execute('SELECT COUNT(*) FROM users').fetchone()[0]
        if not count:
            return None
        archive = DB_PATH.parent / 'archive'
        archive.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        backup_path = archive / f'santas-{stamp}.db'
        try:
            # The source transaction is committed before SQLite's backup API runs.
            conn.commit()
            with sqlite3.connect(backup_path) as backup:
                conn.backup(backup)
            conn.execute('BEGIN IMMEDIATE')
            conn.execute('DELETE FROM users')
            conn.execute('DELETE FROM confirmations')
        except Exception:
            backup_path.unlink(missing_ok=True)
            raise
        return backup_path


def roster():
    with connect() as conn:
        return conn.execute('SELECT username, gift IS NOT NULL FROM users ORDER BY username, user_id').fetchall()
