"""Persistent retry state for non-financial Discord reports. No Discord dependency."""
import asyncio
import datetime
import logging
import sqlite3
import hashlib
import json
import time


class DeliveryQueue:
    def __init__(self, db, scope):
        self.db, self.scope = db, scope
        db.execute('''CREATE TABLE IF NOT EXISTS report_delivery (
            scope TEXT NOT NULL, job TEXT NOT NULL, payload TEXT NOT NULL,
            channel_id INTEGER NOT NULL, due REAL NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0, first_send REAL,
            message_id INTEGER, state TEXT NOT NULL DEFAULT 'pending',
            PRIMARY KEY(scope, job))''')
        db.execute('CREATE INDEX IF NOT EXISTS idx_report_due ON report_delivery(scope,state,due)')
        db.commit()

    def enqueue(self, job, payload, channel_id, delay=0):
        self.db.execute('''INSERT INTO report_delivery(scope,job,payload,channel_id,due) VALUES(?,?,?,?,?)
            ON CONFLICT(scope,job) DO UPDATE SET due=excluded.due
            WHERE report_delivery.state='pending' AND report_delivery.attempts=0''',
            (self.scope, job, json.dumps(payload, sort_keys=True), channel_id, time.time()+delay))

    def due(self):
        return self.db.execute("SELECT * FROM report_delivery WHERE scope=? AND state='pending' AND due<=? ORDER BY due LIMIT 8", (self.scope,time.time())).fetchall()

    async def run_worker(self, bot, deliver):
        """Keep transient storage failures from permanently stopping report delivery."""
        log = logging.getLogger(__name__)
        await bot.wait_until_ready()
        while not bot.is_closed():
            delay = 5
            try:
                for row in self.due():
                    try:
                        await deliver(row)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        log.warning("%s report retry for %s: %s", self.scope, row["job"], type(exc).__name__)
                        self.retry(row["job"])
            except sqlite3.Error:
                log.warning("%s delivery storage temporarily unavailable; retrying", self.scope)
                delay = 30
            await asyncio.sleep(delay)

    def get(self, job):
        return self.db.execute('SELECT * FROM report_delivery WHERE scope=? AND job=?',(self.scope,job)).fetchone()

    def marker(self, job):
        return 'Report ID: '+hashlib.sha256((self.scope+':'+job).encode()).hexdigest()[:24]

    def begin(self, job):
        self.db.execute('UPDATE report_delivery SET first_send=COALESCE(first_send,?) WHERE scope=? AND job=?',(time.time(),self.scope,job))
        self.db.commit()

    def retry(self, job):
        row = self.get(job)
        if row is None or row['state'] != 'pending':
            return
        attempts = int(row['attempts'])+1
        self.db.execute("UPDATE report_delivery SET attempts=?,due=? WHERE scope=? AND job=? AND state='pending'",(attempts,time.time()+min(3600,30*2**min(attempts,7)),self.scope,job))
        self.db.commit()

    def sent(self, job, message_id):
        self.db.execute("UPDATE report_delivery SET state='sent',message_id=? WHERE scope=? AND job=?",(message_id,self.scope,job))

    def cancel(self, job):
        self.db.execute("UPDATE report_delivery SET state='cancelled' WHERE scope=? AND job=? AND state='pending'",(self.scope,job))
        self.db.commit()

    async def reconcile(self, row, channel, bot_user_id):
        """On ambiguous failure, verify delivery before retrying. No blind retry if history fails."""
        if row['first_send'] is None:
            return None
        after = datetime.datetime.fromtimestamp(row['first_send']-10, datetime.timezone.utc)
        marker = self.marker(row['job'])
        count = 0
        async for message in channel.history(after=after, oldest_first=True, limit=501):
            count += 1
            if message.author.id == bot_user_id and (message.content or '').splitlines()[-1:] == ['-# '+marker]:
                return message.id
        if count > 500:
            raise RuntimeError('Report delivery cannot be confirmed in bounded history')
        return None

    def has_earlier_attempt(self, job):
        prefix, sep, revision = job.rpartition(':')
        if not sep or not revision.isdigit() or int(revision) <= 1:
            return False
        return self.db.execute(
            "SELECT 1 FROM report_delivery WHERE scope=? AND job LIKE ? AND job<>? "
            "AND (state='sent' OR first_send IS NOT NULL) LIMIT 1",
            (self.scope, prefix+':%', job),
        ).fetchone() is not None

    def enqueue_revision(self, match_id, payload, channel_id):
        """Keep the newest result revision; identical retries reuse its durable job."""
        prefix = f'{int(match_id)}:'
        rows = self.db.execute('SELECT job,payload,state,channel_id FROM report_delivery WHERE scope=? AND job LIKE ? ORDER BY rowid DESC', (self.scope,prefix+'%')).fetchall()
        encoded = json.dumps(payload, sort_keys=True)
        if rows and rows[0]['payload'] == encoded and rows[0]['channel_id'] == channel_id and rows[0]['state'] != 'cancelled':
            return rows[0]['job']
        self.db.execute("UPDATE report_delivery SET state='cancelled' WHERE scope=? AND job LIKE ? AND state='pending'",(self.scope,prefix+'%'))
        job = prefix+str(len(rows)+1)
        self.enqueue(job,payload,channel_id)
        return job
