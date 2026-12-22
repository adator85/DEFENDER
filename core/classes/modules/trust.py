"""
Trust module for Defender.

This module implements an IP-based trust scoring system that evaluates
the reliability of IRC connections over time.

Trust scores are automatically increased based on user activity and
authentication status. Regular and authenticated users progressively
build trust, while new or unknown IP addresses start with a low score.

The trust system can be used to distinguish trusted users from unknown
users and enforce security policies, connection restrictions, and
channel access rules.

Trust scores are persisted across server restarts and expire after
a configurable period of inactivity.

The system is designed to help protect IRC networks against bots,
abusive connections, and automated attacks.

Rules:
    - New IP addresses start with a trust score of 0.           => OK
    - Users gain 1 point every 5 minutes of connection.         => OK
        - Authenticated users gain 2 points every 5 minutes.
        - Users must be in a channel with at least 3 members to => OK
          accumulate trust points. 
    - Maximum trust score is 10_000.                            => OK
    - Users are trusted if their score is >= 25 or they are
      authenticated.
    - Users below 25 points are considered unknown unless
      authenticated.
    - Trust scores are stored persistently.
    - Scores expire after inactivity:
        * Score < 7: 7 days.                                    => OK
        * Score < 12: 30 days.                                  => OK
        * Score >= 12: 90 days.                                 => OK

Trust is associated with IP addresses, not nicknames.
"""

import asyncio
from datetime import datetime
from time import sleep
from threading import Event as thd_event
from typing import TYPE_CHECKING
from core.definition import MTrust
from core.utils import dt_str_to_datetime


if TYPE_CHECKING:
    from core.loader import Loader


class Trust:

    def __init__(self, loader: 'Loader'):

        if not loader.Config.REPUTATION_SYSTEM:
            return
        
        self.INIT = True

        self.loader = loader
        self.TRUST_DB: list[MTrust] = []

        self.SCORE_INIT = 0
        self.SCORE_MAX = 10_000
        self.SCORE_INC_GAIN = 1
        self.SCORE_MIN_CHANNELS = 1
        self.SCORE_MIN_MEMBERS = 3
        self.SCORE_INC_TIME = 300.0

        self.SCORE_PURGE_7DAYS: float = (60 * 60 * 24) * 7
        self.SCORE_7DAYS = 7
        self.SCORE_PURGE_30DAYS: float = (60 * 60 * 24) * 30
        self.SCORE_30DAYS = 12
        self.SCORE_PURGE_90DAYS: float = (60 * 60 * 24) * 90
        self.SCORE_90DAYS = 12

        self._schema = set(MTrust(ip='', score=0, connected=False).get_attributes())

        self.loader.DThreading.create_thread(self.thread_sys_trust_run, run_once=True)
        self.loader.DAsyncio.create_task(self.aio_trust_sys_sync_to_db, task_flag=True)

        loader.Logs.info("Trust module has been started!")

    def __len__(self) -> int:
        return len(self.TRUST_DB)

    def get(self, ip: str) -> MTrust | None:

        for t in self.TRUST_DB:
            if t.ip == ip:
                return t

        return None

    async def insert(self, trust: MTrust) -> bool:

        if not isinstance(trust, MTrust):
            self.loader.Logs.debug('The trust object is not valid!')
            return False

        if self.get(trust.ip) is None:
            self.TRUST_DB.append(trust)
            await self.insert_db(trust)

            self.loader.Logs.debug('New IP has been recorded: %s', trust.ip)
            return True

        return False

    def update(self, ip: str, score: int) -> bool:

        _trust = self.get(ip)

        if _trust is None:
            self.loader.Logs.debug('Trust entry not found! Update failed!')
            return False

        _trust.score = score

        return True

    async def update_db(self, where_ip: str, **kwargs):
        _table = self.loader.Config.TABLE_TRUST
        _sql_engine = self.loader.Base

        for k, _ in kwargs.items():
            if k not in self._schema:
                raise ValueError(f'Attribute not available: {k}')

        _fields = ', '.join([f'{key} = :{key}' for key, _ in kwargs.items()])
        
        if where_ip.lower() == 'all':
            _sql = f'UPDATE {_table} SET {_fields}'
            await _sql_engine.db_execute_query(_sql, kwargs)
        else:
            kwargs['ip'] = where_ip
            _sql = f'''UPDATE {_table} SET 
                        {_fields}
                    WHERE ip = :ip'''
            await _sql_engine.db_execute_query(_sql, kwargs)

        return

    async def insert_db(self, trust: MTrust):

        _table = self.loader.Config.TABLE_TRUST
        _sql_engine = self.loader.Base
        kwargs = trust.to_dict()

        _fields = ', '.join([f'{key}' for key, _ in kwargs.items()])
        _values = ', '.join([f':{key}' for key, _ in kwargs.items()])

        _sql = f'''INSERT INTO {_table} ({_fields}) VALUES ({_values})'''
        await _sql_engine.db_execute_query(_sql, kwargs)

        del _table, _sql_engine, _fields, _values, _sql
        
        return

    def delete(self, ip: str) -> bool:

        _trust = self.get(ip)

        if _trust is None:
            self.loader.Logs.debug('Trust entry not found! Delete failed!')
            return False

        try:
            self.TRUST_DB.remove(_trust)
            return True
        except ValueError as ve:
            self.loader.Logs.error('Trust object not found! Delete failed!: %s', ve)
            return False

    async def sync_from_db(self):

        if self.INIT:
            _table = self.loader.Config.TABLE_TRUST
            _sql = self.loader.Base

            _q = f'SELECT ip, score, last_seen_datetime, initial_connexion_datetime FROM {_table}'
            _exc_query = await _sql.db_execute_query(_q)
            _results = _exc_query.fetchall()

            for r in _results:
                self.TRUST_DB.append(MTrust(
                    ip=r[0],
                    score=r[1],
                    connected=False,
                    connexion_datetime=None,
                    increment_datetime=None,
                    last_seen_datetime=dt_str_to_datetime(r[2]),
                    initial_connexion_datetime=dt_str_to_datetime(r[3])
                ))

            self.INIT = False

    async def aio_trust_sys_sync_to_db(self, event: asyncio.Event):
        _table = self.loader.Config.TABLE_TRUST
        try:
            while event.is_set():
                _trust_db = self.TRUST_DB.copy()
                for t in _trust_db:
                    if t.score >= self.SCORE_MAX:
                        await self.update_db(where_ip=t.ip,
                                             connected=t.connected,
                                             increment_datetime=t.increment_datetime,
                                             last_seen_datetime=t.last_seen_datetime,
                                             connexion_datetime=t.connexion_datetime)
                        continue

                    _exc = await self.loader.Base.db_execute_query(f'SELECT ip FROM {_table} WHERE ip = :ip', {'ip': t.ip})
                    _res = _exc.fetchone()
                    if _res:
                        _obj = t.to_dict()
                        _obj.pop('initial_connexion_datetime', None)
                        _obj.pop('ip', None)

                        await self.update_db(where_ip=t.ip, **_obj)
                    else:
                        await self.insert_db(t)

                await asyncio.sleep(1.5)

            # Reset database
            await self.update_db(where_ip='All',
                                 connected=False,
                                 connexion_datetime=None,
                                 increment_datetime=None)

            self.loader.Logs.debug("Task sync_to_db stopped!")

        except asyncio.CancelledError as ce:
            # Reset database
            await self.update_db(where_ip='All',
                                    connected=False,
                                    connexion_datetime=None,
                                    increment_datetime=None)
            self.loader.Logs.debug("Task sync_to_db cancelled: %s", ce)
            raise

    def sync(self):
        _users_ip = set([c.remote_ip for c in self.loader.User.UID_DB])

        for t in self.TRUST_DB:
            _current_dt = datetime.now()
            if t.ip not in _users_ip:
               t.connected = False
               t.connexion_datetime = None
               t.increment_datetime = None
            else:
                if not t.connected:
                    t.connected = True
                    t.connexion_datetime = _current_dt
                    t.last_seen_datetime = _current_dt
                    t.increment_datetime = _current_dt

    def get_info_from_ip_address(self, remote_ip: str):
        _users = self.loader.User.get_users_from_remote_ip(remote_ip)
        _uids = set([u.uid for u in _users])
        chan_obj = self.loader.Channel

        total_members = 0
        total_channels = 0

        for c in chan_obj.UID_CHANNEL_DB:
            for s in c.members:
                if s.uid in _uids:
                    total_members += len(c.members)
                    total_channels += 1

        return (total_channels, total_members)

    def thread_sys_trust_run(self, event: thd_event):

        while event.is_set():
            self.sync()
            _current_dt = datetime.now()
            
            for t in self.TRUST_DB:
                if t.connected:

                    if t.increment_datetime:
                        _diff = (datetime.now() - t.increment_datetime).total_seconds()
                        if t.score < self.SCORE_MAX:
                            if (_diff // self.SCORE_INC_TIME) > 0:
                                t.last_seen_datetime = _current_dt
                                # Increment current users
                                if (t.score + self.SCORE_INC_GAIN) < self.SCORE_MAX:
                                    total_channels, total_members = self.get_info_from_ip_address(t.ip)

                                    if total_channels > self.SCORE_MIN_CHANNELS and total_members > self.SCORE_MIN_MEMBERS:
                                        t.score += self.SCORE_INC_GAIN

                                    t.increment_datetime = _current_dt
                        else:
                            if (_diff // self.SCORE_INC_TIME) > 0:
                                t.last_seen_datetime = _current_dt
                                t.increment_datetime = _current_dt

                if t.last_seen_datetime:
                    _diff_last_seen = (datetime.now() - t.last_seen_datetime).total_seconds()

                    if t.score < self.SCORE_7DAYS and (_diff_last_seen // self.SCORE_PURGE_7DAYS) > 0:
                        t.score = 0
                    elif (t.score >= self.SCORE_7DAYS and t.score < self.SCORE_30DAYS) and (_diff_last_seen // self.SCORE_PURGE_30DAYS) > 0:
                        t.score = 0
                    elif t.score >= self.SCORE_90DAYS and (_diff_last_seen // self.SCORE_PURGE_90DAYS) > 0:
                        t.score = 0
                    else:
                        pass


            sleep(0.5)

        self.loader.Logs.debug("thread_sys_trust_run: Thread stopped!")
