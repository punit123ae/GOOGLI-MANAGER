"""Scorecard-based publication identity. Never infer old number-only records."""
import asyncio
import datetime
import sqlite3
import time
from contextlib import closing


class ResultPublisher:
    def __init__(self, path='auto_results.db'):
        self.path = path
        self.lock = asyncio.Lock()
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS result_publications (
                guild_id INTEGER NOT NULL, source_id INTEGER NOT NULL, match_no TEXT NOT NULL,
                channel_id INTEGER NOT NULL, schedule_id INTEGER, created REAL NOT NULL,
                message_id INTEGER, PRIMARY KEY(guild_id,source_id))''')
            db.execute('CREATE INDEX IF NOT EXISTS idx_result_schedule ON result_publications(guild_id,schedule_id,match_no)')

    def get(self, guild_id, source_id):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            return db.execute('SELECT * FROM result_publications WHERE guild_id=? AND source_id=?',(guild_id,source_id)).fetchone()

    def known_sources(self, guild_id):
        with closing(sqlite3.connect(self.path)) as db:
            return {r[0] for r in db.execute('SELECT source_id FROM result_publications WHERE guild_id=? AND message_id IS NOT NULL',(guild_id,))}

    def schedule_numbers(self, guild_id, schedule_id):
        with closing(sqlite3.connect(self.path)) as db:
            return {int(r[0]) for r in db.execute('SELECT match_no FROM result_publications WHERE guild_id=? AND schedule_id=? AND message_id IS NOT NULL',(guild_id,schedule_id)) if str(r[0]).isdigit()}

    def _mark(self, guild_id, source_id, message_id):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('UPDATE result_publications SET message_id=? WHERE guild_id=? AND source_id=?',(message_id,guild_id,source_id))

    async def publish(self, guild_id, source_id, match_no, channel, bot_user_id, body, *, schedule_id=None, force=False, **send_options):
        marker = f'-# Scorecard ID: {source_id}'
        async with self.lock:
            row = self.get(guild_id,source_id)
            if row and row['message_id'] is not None and not force:
                return None
            if row and row['message_id'] is None:
                if row['channel_id'] != channel.id:
                    raise RuntimeError('Previous delivery is unresolved in another channel')
                after = datetime.datetime.fromtimestamp(row['created']-10,datetime.timezone.utc)
                count=0
                async for message in channel.history(after=after,oldest_first=True,limit=501):
                    count+=1
                    if message.author.id == bot_user_id and (message.content or '').splitlines()[-1:] == [marker]:
                        self._mark(guild_id,source_id,message.id)
                        return None
                if count > 500:
                    raise RuntimeError('Cannot confirm previous delivery in bounded history')
            if row is None or force and row['message_id'] is not None:
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute('''INSERT INTO result_publications(guild_id,source_id,match_no,channel_id,schedule_id,created,message_id)
                        VALUES(?,?,?,?,?,?,NULL) ON CONFLICT(guild_id,source_id) DO UPDATE SET match_no=excluded.match_no,
                        channel_id=excluded.channel_id,schedule_id=excluded.schedule_id,created=excluded.created,message_id=NULL''',
                        (guild_id,source_id,str(match_no),channel.id,schedule_id,time.time()))
            message = await channel.send(body+'\n'+marker,**send_options)
            self._mark(guild_id,source_id,message.id)
            return message


def publisher_for(bot):
    value = getattr(bot,'_result_publisher',None)
    if value is None:
        value = ResultPublisher()
        bot._result_publisher = value
    return value
