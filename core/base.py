import asyncio
import dataclasses
import os
import re
import json
import socket
import threading
import ipaddress
import ast
import requests
import concurrent.futures
import core.definition as dfn
from pathlib import Path
from dataclasses import fields
from typing import Any, Callable, Mapping, Optional, TYPE_CHECKING
from base64 import b64decode, b64encode
from sqlalchemy import create_engine, Engine, Connection, CursorResult
from sqlalchemy.sql import text

if TYPE_CHECKING:
    from core.loader import Loader

class Base:

    def __init__(self, loader: 'Loader') -> None:

        self.Loader = loader
        self.Config = loader.Config
        self.Settings = loader.Settings
        self.Utils = loader.Utils
        self.logs = loader.Logs

        # Liste des timers en cours
        self.running_timers: list[threading.Timer] = self.Settings.RUNNING_TIMERS

        # Liste des threads en cours
        self.running_threads: list[dfn.DThread] = self.Settings.RUNNING_THREADS

        # Les sockets ouvert
        self.running_sockets: list[socket.socket] = self.Settings.RUNNING_SOCKETS

        # List of all asyncio tasks
        self.running_iotasks: list[dfn.DTask] = self.Settings.RUNNING_ASYNC_TASKS

        # List of all asyncio threads pool executors
        self.running_iothreads: list[dfn.MThread] = self.Settings.RUNNING_ASYNC_THREADS

        # Liste des fonctions en attentes
        self.periodic_func: dict[int, Any] = self.Settings.PERIODIC_FUNC

        # Init install variable
        self.install: bool = False
        
        # Init database connection
        self.engine, self.cursor = self.db_init()
        
    async def init(self) -> None:
        await self.__create_db()

    def set_current_defender_version(self) -> bool:
        """This will put the current version of Defender
        located in version.json
        """
        version_filename = Path('version.json')

        try:
            with open(version_filename, 'r') as version_data:
                current_version:dict[str, str] = json.load(version_data)
                self.Config.CURRENT_VERSION = current_version['version']
                return True

        except FileNotFoundError as fe:
            self.Loader.Logs.error('File Not Found: %s', fe)
            return False
        except Exception as err:
            self.Loader.Logs.error('Error file: %s', err, exc_info=True)
            return False

        return False

    def get_latest_version(self) -> bool:
        token = ''
        json_url = 'https://raw.githubusercontent.com/adator85/DEFENDER/main/version.json'
        headers = {
            'Authorization': f'token {token}',
            'Accept': 'application/vnd.github.v3.raw'  # Ask for raw file.
        }

        with requests.Session() as sess:
            try:
                if token == '':
                    response = sess.get(json_url, timeout=self.Config.API_TIMEOUT)
                else:
                    response = sess.get(json_url, headers=headers, timeout=self.Config.API_TIMEOUT)

                response.raise_for_status()  # Vérifie si la requête a réussi
                json_response:dict = response.json()
                self.Config.LATEST_VERSION = json_response.get('version', '')
                self.logs.debug('[ VERSION GITHUB ] Latest Github Version is %s', self.Config.LATEST_VERSION)
                return True

            except requests.HTTPError as err:
                self.logs.error('Github not available to fetch latest version: %s', err)
                return False
            except Exception as err:
                self.logs.error('Github not available to fetch latest version %s', err)
                return False

        return False

    def check_for_new_version(self) -> bool:
        """Check if there is a new version available

        Returns:
            bool: True if there is a new version available
        """
        try:
            self.logs.debug('[ VERSION ] Checking for a new service version')

            # Assigner la version actuelle de Defender
            self.set_current_defender_version()

            latest_version = self.Config.LATEST_VERSION or '0.0.0'
            current_version = self.Config.CURRENT_VERSION or '0.0.0'

            _current_version = tuple(map(int, current_version.split('.')))
            _latest_version = tuple(map(int, latest_version.split('.')))

            if _current_version < _latest_version:
                self.logs.info('[ VERSION ] New version of %s is available: %s >>> %s',
                               self.Loader.Config.SERVICE_NICKNAME, current_version, latest_version)
                return True
            else:
                return False

        except ValueError as ve:
            self.logs.error('[ VERSION ] Impossible to convert in version number : %s', ve)
            return False
        except AttributeError as atterr:
            self.logs.error('[ VERSION ] Attribute Error: %s', atterr)
            return False
        except Exception as err:
            self.logs.error('[ VERSION ] General Error: %s', err)
            return False

    async def create_log(self, log_message: str) -> None:
        """Enregiste les logs

        Args:
            log_message (str): Le message a enregistrer

        Returns:
            None: Aucun retour
        """
        sql_insert = f"INSERT INTO {self.Config.TABLE_LOG} (datetime, server_msg) VALUES (:datetime, :server_msg)"
        mes_donnees = {'datetime': str(self.Utils.get_sdatetime()),'server_msg': f'{log_message}'}
        await self.db_execute_query(sql_insert, mes_donnees)

        return None

    async def log_cmd(self, user_cmd: str, cmd: str) -> None:
        """Enregistre les commandes envoyées par les utilisateurs

        Args:
            user_cmd (str): The user who performed the command
            cmd (str): la commande a enregistrer
        """
        forbidden_keywords = ['auth', 'editaccess', 'addaccess', 'firstauth']
        cmd_output = cmd.replace(self.Config.SERVICE_PREFIX, '')
        cmd_split = cmd_output.split()
        if len(cmd_split) > 0:
            if cmd_split[0].lower() in forbidden_keywords:
                cmd = f'{cmd_split[0]} *******'

            insert_cmd_query = f"INSERT INTO {self.Config.TABLE_COMMAND} (datetime, user, commande) VALUES (:datetime, :user, :commande)"
            mes_donnees = {'datetime': self.Utils.get_sdatetime(), 'user': user_cmd, 'commande': cmd}
            await self.db_execute_query(insert_cmd_query, mes_donnees)

        return None

    async def db_sync_core_config(self, module_name: str, dataclass_obj: type[dataclasses.dataclass]) -> bool:
        """Sync module local parameters with the database
        if new module then local param will be stored in the database
        if old module then db param will be moved to the local dataclassObj
        if new local param it will be stored in the database
        if local param was removed then it will also be removed from the database

        Args:
            module_name (str): The module name ex. mod_defender
            dataclass_obj (object): The Dataclass object

        Returns:
            bool: _description_
        """
        try:
            current_date = self.Utils.get_sdatetime()
            core_table = self.Config.TABLE_CONFIG

            # Add local parameters to DB
            for field in fields(dataclass_obj):
                param_key = field.name
                param_value = str(getattr(dataclass_obj, field.name))

                param_to_search = {'module_name': module_name, 'param_key': param_key}

                search_query = f'''SELECT id FROM {core_table} WHERE module_name = :module_name AND param_key = :param_key'''
                excecute_search_query = await self.db_execute_query(search_query, param_to_search)
                result_search_query = excecute_search_query.fetchone()

                if result_search_query is None:
                    # If param and module_name doesn't exist create the record
                    param_to_insert = {'datetime': current_date,'module_name': module_name,
                                       'param_key': param_key,'param_value': param_value}

                    insert_query = f'''INSERT INTO {core_table} (datetime, module_name, param_key, param_value) 
                                        VALUES (:datetime, :module_name, :param_key, :param_value)
                                    '''
                    execution = await self.db_execute_query(insert_query, param_to_insert)

                    if execution.rowcount > 0:
                        self.logs.debug('New parameter added to the database: %s --> %s',
                                        param_key, param_value)

            # Delete from DB unused parameter
            query_select = f"SELECT module_name, param_key, param_value FROM {core_table} WHERE module_name = :module_name"
            parameter = {'module_name': module_name}
            execute_query_select = await self.db_execute_query(query_select, parameter)
            result_query_select = execute_query_select.fetchall()

            for result in result_query_select:
                db_mod_name, db_param_key, db_param_value = result
                if not hasattr(dataclass_obj, db_param_key):
                    mes_donnees = {'param_key': db_param_key, 'module_name': db_mod_name}
                    execute_delete = await self.db_execute_query(f'DELETE FROM {core_table} WHERE module_name = :module_name and param_key = :param_key', mes_donnees)
                    if execute_delete.rowcount > 0:
                        self.logs.debug('A parameter has been deleted from the database: %s --> %s | Mod: %s',
                                        db_param_key, db_param_value, db_mod_name)

            # Sync local variable with Database
            query = f"SELECT param_key, param_value FROM {core_table} WHERE module_name = :module_name"
            parameter = {'module_name': module_name}
            response = await self.db_execute_query(query, parameter)
            result = response.fetchall()

            for param, value in result:
                if isinstance(getattr(dataclass_obj, param), list):
                    value = ast.literal_eval(value)

                setattr(dataclass_obj, param, self.convert_to_int(value))

            return True

        except AttributeError as attrerr:
            self.logs.error('Attribute Error: %s', attrerr)
            return False
        except Exception as err:
            self.logs.error('General Error: %s', err, exc_info=True)
            return False

    async def db_update_core_config(self, module_name:str, dataclass_obj: object,
                                    param_key:str, param_value: str) -> bool:

        core_table = self.Config.TABLE_CONFIG
        # Check if the param exist
        if not hasattr(dataclass_obj, param_key):
            self.logs.error("Le parametre %s n'existe pas dans la variable global", param_key)
            return False

        mes_donnees = {'module_name': module_name, 'param_key': param_key, 'param_value': param_value}
        search_param_query = f"SELECT id FROM {core_table} WHERE module_name = :module_name AND param_key = :param_key"
        result = await self.db_execute_query(search_param_query, mes_donnees)
        is_param_exist = result.fetchone()

        if not is_param_exist is None:
            mes_donnees = {'datetime': self.Utils.get_sdatetime(),
                           'module_name': module_name,
                           'param_key': param_key,
                           'param_value': param_value
                           }
            query = f'''UPDATE {core_table} SET datetime = :datetime, param_value = :param_value WHERE module_name = :module_name AND param_key = :param_key'''
            update = await self.db_execute_query(query, mes_donnees)
            updated_rows = update.rowcount
            if updated_rows > 0:
                setattr(dataclass_obj, param_key, self.convert_to_int(param_value))
                self.logs.debug('Parameter updated : %s: %s | Module: %s',
                                param_key, param_value, module_name)
            else:
                self.logs.error('Parameter NOT updated : %s: %s | Module: %s',
                                param_key, param_value, module_name)
        else:
            self.logs.error('Parameter and Module do not exist: Param (%s) - Value (%s) | Module (%s)',
                            param_key, param_value, module_name)

        return True

    async def db_create_first_admin(self) -> None:

        user = await self.db_execute_query(f"SELECT id FROM {self.Config.TABLE_ADMIN}")
        if not user.fetchall():
            admin = self.Config.OWNER
            password = self.Utils.hash_password(self.Config.PASSWORD)

            mes_donnees = {'createdOn': self.Utils.get_sdatetime(), 
                           'user': admin, 
                           'password': password, 
                           'hostname': '*', 
                           'vhost': '*', 
                           'language': 'EN',
                           'level': 5
                           }
            await self.db_execute_query(f"""
                                  INSERT INTO {self.Config.TABLE_ADMIN} 
                                  (createdOn, user, password, hostname, vhost, language, level) 
                                  VALUES 
                                  (:createdOn, :user, :password, :hostname, :vhost, :language, :level)"""
                                  , mes_donnees)

        return None

    def create_timer(self, time_to_wait: float, func: Callable[..., object],
                     func_args: tuple = ()) -> None:

        try:
            t = threading.Timer(interval=time_to_wait, function=func, args=func_args)
            t.name = func.__name__
            t.start()

            self.running_timers.append(t)

            self.logs.debug("-- Timer ID : %s | Running Threads : %s",
                            str(t.ident), len(threading.enumerate()))

            return None

        except AssertionError as ae:
            self.logs.error('Assertion Error -> %s', ae)
            return None

    def create_thread(self, func: Callable[..., object], *args, run_once: bool = False, daemon: bool = True) -> None:
        """Create a new thread and store it into running_threads variable
        The created thread must always start with a threading.Event parameter.

        Args:
            func (object): The method/function you want to execute via this thread
            args (tuple, optional): Arguments of the function/method. Defaults to ().
            run_once (bool, optional): If you want to ensure that this method/function run once. Defaults to False.
            daemon (bool, optional): If you want to ensure that this method/function run only once. Defaults to True.
        """
        try:
            def custom_hook(_args: threading.ExceptHookArgs) -> None:
                __thread = _args.thread
                if __thread is not None:
                    __name = __thread.name
                    __id = __thread.ident
                    if isinstance(_args.exc_value, TypeError):
                        self.logs.error("You must add 'event' as first argument to your thread function '%s-%s-%s'",
                                        __name, __id, _args.exc_value)
                        return None

                    self.logs.error('Thread failed: %s (%s) %s-%s',
                                    _args.exc_value,
                                    type(_args.exc_value),
                                    __name, __id)
                return None

            threading.excepthook = custom_hook
            _event = threading.Event()
            _event.set() # set the flag to true
            _name = func.__name__
            _init_args = [_event]
            _init_args.extend(list(args))
            _final_args = tuple(_init_args)

            # Clean unused threads first
            self.garbage_collector_thread()

            if run_once:
                for thread in self.running_threads:
                    if thread.thread.name == _name:
                        return None

            _thread = threading.Thread(target=func, args=_final_args, name=_name, daemon=daemon)
            _thread.start()

            self.running_threads.append(dfn.DThread(_thread, _event))
            self.logs.debug('[THREAD V2 START] ID: %s | NAME: %s | #THREADS: %s',
                            _thread.ident, _thread.name, len(threading.enumerate()))

        except Exception as err:
            self.logs.error('General Error: %s', err, exc_info=True)

    def is_thread_alive(self, thread_name: str) -> bool:
        """Check if the thread is still running! using the is_alive method of Threads.

        Args:
            thread_name (str): The thread name

        Returns:
            bool: True if is alive
        """
        for _dthread in self.running_threads:
            thread = _dthread.thread
            if thread.name.lower() == thread_name.lower():
                if thread.is_alive():
                    return True
                else:
                    return False

        return False

    def is_thread_exist(self, thread_name: str) -> bool:
        """Check if the thread exist in the local var (running_threads)

        Args:
            thread_name (str): The thread name

        Returns:
            bool: True if the thread exist
        """
        for _dthread in self.running_threads:
            thread = _dthread.thread
            if thread.name.lower() == thread_name.lower():
                    return True

        return False

    def thread_count(self, thread_name: str) -> int:
        """This method return the number of existing threads 
        currently running or not running

        Args:
            thread_name (str): The name of the thread

        Returns:
            int: Number of threads
        """
        with self.Settings.THLOCK:
            count = 0
            for _dthread in self.running_threads:
                _thread = _dthread.thread
                if thread_name.lower() == _thread.name.lower():
                    count += 1

            return count

    def garbage_collector_timer(self) -> None:
        """Methode qui supprime les timers qui ont finis leurs job
        """
        try:
            for timer in self.running_timers:
                if not timer.is_alive():
                    timer.cancel()
                    self.running_timers.remove(timer)
                    self.logs.debug('-- Timer %s removed', str(timer))
                else:
                    self.logs.debug('--* Timer %s Still running ...', str(timer))

        except AssertionError as ae:
            self.logs.error('Assertion Error -> %s', ae)

    def garbage_collector_thread(self) -> None:
        """Methode qui supprime les threads qui ont finis leurs job
        """
        try:
            _iothreads = self.running_iothreads.copy()
            _threads = self.running_threads.copy()

            for _dthread in _threads:
                _thread = _dthread.thread
                if not _thread.is_alive():
                    self.running_threads.remove(_dthread)
                    self.logs.debug('[THREAD V2 CLEAN] ID: %s | NAME: %s',
                                    _thread.native_id, _thread.name)

            for _iothread in _iothreads:
                _iothd = _iothread.thread_obj
                if not _iothd.is_alive():
                    self.running_iothreads.remove(_iothread)
                    _iothread.executor.shutdown()
                    self.logs.debug('[IO THREAD CLEAN] ID: %s | NAME: %s',
                                    _iothd.native_id, _iothd.name)

            _threads_queues = list(concurrent.futures.thread._threads_queues.items())
            if len(_threads_queues) > 0:
                tq: dict[threading.Thread, Any] = dict(concurrent.futures.thread._threads_queues).copy()
                for t, q in tq.items():
                    if not t.is_alive():
                        self.logs.debug('IO Threads in queue to delete: %s (%s)', t.name, t.native_id)
                        dict(concurrent.futures.thread._threads_queues).pop(t, None)

        except Exception as err:
            self.logs.error('General Error: %s', err, exc_info=True)

    def garbage_collector_sockets(self) -> None:

        for soc in self.running_sockets:
            while soc.fileno() != -1:
                self.logs.debug(soc.fileno())
                soc.close()

            soc.close()
            self.running_sockets.remove(soc)
            self.logs.debug('-- Socket ==> closed %s', str(soc.fileno()))

    def garbage_collector_tasks(self) -> None:
        """Methode qui supprime les threads qui ont finis leurs job
        """
        _dtasks = self.running_iotasks.copy()

        for _dtask in _dtasks:
            _task = _dtask.task
            try:
                if _task.cancelled() or _task.done():
                    self.running_iotasks.remove(_dtask)
                    self.logs.debug('[IO TASK REMOVED] %s has been removed!', _task.get_name())
            except asyncio.exceptions.CancelledError as cerr:
                self.logs.debug('[IO TASK CANCELLED ERROR] %s (%s) CancelledError reached!',
                                _task.get_name(), cerr)

    def db_init(self) -> tuple[Engine, Connection]:

        _data_path = Path('data')
        _db_path = _data_path.joinpath(self.Config.DB_PATH)
        _db_fullpath = _db_path.joinpath(self.Config.DB_NAME)

        if not _data_path.exists():
            self.logs.info('Create data/ folder!')
            _data_path.mkdir()

        if not _db_path.exists():
            self.install = True
            _db_path.mkdir()

        engine = create_engine(f'sqlite:///{_db_fullpath.__str__()}.db', echo=False)
        cursor = engine.connect()

        del _data_path, _db_path, _db_fullpath

        self.logs.info("-- Database connexion has been initiated")
        return engine, cursor

    async def __create_db(self) -> None:

        table_core_log = f'''CREATE TABLE IF NOT EXISTS {self.Config.TABLE_LOG} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            datetime TEXT,
            server_msg TEXT
            ) 
        '''

        table_core_config = f'''CREATE TABLE IF NOT EXISTS {self.Config.TABLE_CONFIG} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            datetime TEXT,
            module_name TEXT,
            param_key TEXT,
            param_value TEXT
            )
        '''

        table_core_log_command = f'''CREATE TABLE IF NOT EXISTS {self.Config.TABLE_COMMAND} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            datetime TEXT,
            user TEXT,
            commande TEXT
            )
        '''

        table_core_module = f'''CREATE TABLE IF NOT EXISTS {self.Config.TABLE_MODULE} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            datetime TEXT,
            user TEXT,
            module_name TEXT,
            isdefault INTEGER
            )
        '''
        
        table_core_channel = f'''CREATE TABLE IF NOT EXISTS {self.Config.TABLE_CHANNEL} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            datetime TEXT,
            module_name TEXT,
            channel_name TEXT
            )
        '''

        table_core_admin = f'''CREATE TABLE IF NOT EXISTS {self.Config.TABLE_ADMIN} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            createdOn TEXT,
            user TEXT,
            hostname TEXT,
            vhost TEXT,
            password TEXT,
            fingerprint TEXT,
            language TEXT,
            level INTEGER
            )
        '''

        table_core_trust = f'''CREATE TABLE IF NOT EXISTS {self.Config.TABLE_TRUST} (
            ip TEXT PRIMARY KEY,
            score INTEGER,
            connected INTEGER,
            connexion_datetime TEXT,
            increment_datetime TEXT,
            last_seen_datetime TEXT,
            initial_connexion_datetime TEXT
            )
        '''

        await self.db_execute_query(table_core_log)
        await self.db_execute_query(table_core_log_command)
        await self.db_execute_query(table_core_module)
        await self.db_execute_query(table_core_admin)
        await self.db_execute_query(table_core_channel)
        await self.db_execute_query(table_core_config)
        await self.db_execute_query(table_core_trust)

        # Patch database
        await self.db_patch(self.Config.TABLE_ADMIN, "language", "TEXT")

        if self.install:
            await self.Loader.ModuleUtils.db_register_module('mod_command', 'sys', True)
            await self.Loader.ModuleUtils.db_register_module('mod_defender', 'sys', True)
            self.install = False

        return None

    async def db_execute_query(self, query:str, params: dict | None = None) -> CursorResult:

        async with self.Loader.Settings.AILOCK:
            insert_query = text(query)
            if not params:
                response = self.cursor.execute(insert_query)
            else:
                response = self.cursor.execute(insert_query, params)

            self.cursor.commit()

            return response

    async def db_is_column_exist(self, table_name: str, column_name: str) -> bool:
        q = await self.db_execute_query(f"PRAGMA table_info({table_name})")
        existing_columns = [col[1] for col in q.fetchall()]

        if column_name in existing_columns:
            return True
        else:
            return False

    async def db_patch(self, table_name: str, column_name: str, column_type: str) -> bool:
        if not await self.db_is_column_exist(table_name, column_name):
            patch = f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_type}"
            update_row = f"UPDATE {table_name} SET language = 'EN' WHERE language is null"
            await self.db_execute_query(patch)
            await self.db_execute_query(update_row)
            self.logs.debug("The patch has been applied")
            self.logs.debug("Table name: %s, Column name: %s, Column type: %s",
                            table_name, column_name, column_type)
            return True
        else:
            return False

    def db_close(self) -> None:
        try:
            self.cursor.close()
            self.logs.debug("Database engine closed!")
        except AttributeError as ae:
            self.logs.error("Attribute Error : %s", ae)

    @staticmethod
    def convert_to_int(value: Any) -> Optional[int]:
        """Convert a value to int

        Args:
            value (any): Value to convert to int if possible

        Returns:
            int: Return the int value or None if not possible
        """
        try:
            response = int(value)
            return response
        except ValueError:
            return None
        except TypeError:
            return None

    def is_valid_ip(self, ip_to_control: str) -> bool:

        try:
            if ip_to_control in self.Config.WHITELISTED_IP:
                return False

            ipaddress.ip_address(ip_to_control)
            return True
        except ValueError:
            return False

    def is_valid_email(self, email_to_control: str) -> bool:
        """Check if the email is valid

        Args:
            email_to_control (str): email to control

        Returns:
            bool: True is the email is correct
        """
        try:
            pattern = '^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+.[a-zA-Z0-9-.]+$'
            if re.match(pattern, email_to_control):
                return True
            else:
                return False

        except Exception as err:
            self.logs.error('General Error: %s', err)
            return False

    def decode_ip(self, ip_b64encoded: str) -> Optional[str]:
        try:
            binary_ip = b64decode(ip_b64encoded)
            decoded_ip = ipaddress.ip_address(binary_ip)

            return decoded_ip.exploded
        except ValueError as ve:
            self.logs.critical('This remote ip (%s) is not valid : %s',
                               ip_b64encoded, ve)
            return None

    def encode_ip(self, remote_ip_address: str) -> Optional[str]:

        binary_ip = socket.inet_aton(remote_ip_address)
        try:
            encoded_ip = b64encode(binary_ip).decode()

            return encoded_ip
        except ValueError as ve:
            self.logs.error('This remote ip is not valid : %s', ve)
            return None
        except Exception as err:
            self.logs.error('General Error: %s', err, exc_info=True)
            return None

    def execute_periodic_action(self) -> None:

        if not self.periodic_func:
            # Run Garbage Collector Timer
            self.garbage_collector_timer()
            self.garbage_collector_thread()
            self.garbage_collector_tasks()
            # self.garbage_collector_sockets()
            return None

        for key, value in self.periodic_func.items():
            obj: Callable[..., object] = value['object']
            method_name = value['method_name']
            param: list = value['param']
            func: Any = getattr(obj, method_name, None)
            if func is not None:
                func(*param)

        # Vider le dictionnaire de fonction
        self.periodic_func.clear()
        return None

    def execute_dynamic_method(self, obj: Callable[..., object], method_name: str, params: list) -> None:
        """#### Ajouter les méthodes a éxecuter dans un dictionnaire
        Les methodes seront exécuter par heartbeat.

        Args:
            obj (object): Une instance de la classe qui va etre executer
            method_name (str): Le nom de la méthode a executer
            params (list): les parametres a faire passer

        Returns:
            None: aucun retour attendu
        """
        self.periodic_func[len(self.periodic_func) + 1] = {
            'object': obj,
            'method_name': method_name,
            'param': params
            }

        self.logs.debug('Method to execute : %s', str(self.periodic_func))
        return None

    def stop_all_sockets(self) -> None:

        _sockets = self.running_sockets.copy()
        self.logs.debug("=======> Closing all Sockets!")
        for soc in _sockets:
            soc.close()
            while soc.fileno() != -1:
                soc.close()
            self.running_sockets.remove(soc)
            self.logs.debug('> Socket ==> closed %s', str(soc.fileno()))

    def stop_all_threads(self) -> None:
        self.logs.debug("=======> Closing all Threads")
        _dthreads = self.running_threads.copy()
        for _dthread in _dthreads:
            _thread = _dthread.thread
            _event = _dthread.event

            # Set the flag to false
            _event.clear()
            self.logs.debug("[THREAD V2 STOP] ID: %s | NAME: %s | LIVE: %s",
                            _thread.ident, _thread.name, 'Yes' if _thread.is_alive() else 'No')
            _thread.join(timeout=5)
            self.running_threads.remove(_dthread)

    def stop_all_io_threads(self) -> None:

        # STOP ALL IO-THREADS
        self.logs.debug("=======> Closing all IO Threads")
        _iothreads = self.running_iothreads.copy()
        for t in _iothreads:
            self.logs.debug('=======> Closing thread name %s', t.thread_obj.name)
            if t.thread_event is not None:
                t.thread_event.clear()
            t.executor.shutdown()

        _running_threads = threading.enumerate()
        _threads_queues = list(concurrent.futures.thread._threads_queues.items())
        if len(_running_threads) > 1 or len(_threads_queues) > 0:
            self.logs.debug('Running threads: %s,', _running_threads)
            tq: Mapping[Any, Any] = dict(concurrent.futures.thread._threads_queues).copy()
            for t, q in tq.items():
                self.logs.debug('IO Threads in queue: %s', t)
                dict(concurrent.futures.thread._threads_queues).pop(t, None)

    async def stop_all_timers(self) -> None:

        _timers = self.running_timers.copy()
        # STOP ALL TIMERS
        self.logs.debug("=======> Closing all timers!")
        for timer in _timers:
            while timer.is_alive():
                self.logs.debug('> waiting for %s to close', timer.name)
                timer.cancel()
                await asyncio.sleep(0.2)
            self.running_timers.remove(timer)
            self.logs.debug('> Cancelling %s %s', timer.name, timer.native_id)

    async def stop_all_tasks(self) -> None:
        self.logs.debug("=======> Closing all IO TASKS!")

        try:
            _tasks = list(self.running_iotasks)
            self.running_iotasks.clear()
        except Exception as e:
            self.logs.error("[IO TASKS] copy impossible of running_iotasks: %r", e)
            return

        # 1. Release events loop
        for _dtask in _tasks:
            try:
                if _dtask.event is not None:
                    _dtask.event.clear()
            except Exception as e:
                self.logs.debug("[IO TASK] Error on event %s: %r", _dtask.task.get_name(), e)

        # 2. Cancel all tasks
        for _dtask in _tasks:
            try:
                if not _dtask.task.done():
                    _dtask.task.cancel()
            except Exception as e:
                self.logs.debug("[IO TASK] Impossible to cancel %s: %r", _dtask.task.get_name(), e)

        # 3. Wait for all tasks with 5 secondes timeout
        pending = [d.task for d in _tasks if not d.task.done()]
        if pending:
            try:
                _, still_pending = await asyncio.wait(pending, timeout=5)
                for _t in still_pending:
                    self.logs.debug("[IO TASK] %s did not respond to cancel", _t.get_name())
            except asyncio.CancelledError:
                self.logs.error("[IO TASKS] Tasks cancelled by caller")
            except Exception as e:
                self.logs.error("[IO TASKS] Error when waiting the tasks: %r", e)

        # 4. Retrieve results and exceptions to avoid warnings
        for _dtask in _tasks:
            try:
                _t = _dtask.task
                if not _t.done():
                    self.logs.debug("[IO TASK] %s still active after stop", _t.get_name())
                elif _t.cancelled():
                    self.logs.debug("[IO TASK] %s cancelled", _t.get_name())
                else:
                    exc = _t.exception()
                    if exc is not None:
                        self.logs.debug("[IO TASK CRASH] %s : %r", _t.get_name(), exc)
            except Exception as e:
                self.logs.debug("[IO TASK] Error when reading the result: %r", e)

    async def on_serv_shutdown(self):
        """This method is running whenever the server is going to
        shutdown!
        """
        loader = self.Loader
        _modules = list(self.Loader.ModuleUtils.model_get_loaded_modules())

        # Unload Modules.
        for _mod in _modules:
            await loader.ModuleUtils.unload_one_module(_mod.module_name)

        # STOP CORRECTLY TASKS
        _tasks: list[asyncio.Task] = [asyncio.create_task(loader.Base.stop_all_timers()),
                                      asyncio.create_task(loader.Base.stop_all_tasks())]
        if loader.RpcServer.live:
            _tasks.append(asyncio.create_task(loader.RpcServer.stop_rpc_server()))
        
        await asyncio.gather(*_tasks)

        del (_tasks, loader, _modules)

        for _t in self.Settings.RUNNING_ASYNC_TASKS:
            if _t.event:
                _t.event.clear()

        # STOP ALL SOCKETS
        self.stop_all_sockets()

        # STOP ALL IO-THREADS
        self.stop_all_io_threads()
        self.stop_all_threads()

        self.execute_periodic_action()

        self.logs.debug('IO Threads: %s', len(self.running_iothreads))
        self.logs.debug('Old Threads: %s', len(self.running_threads))
        self.logs.debug('IO Tasks: %s', len(self.running_iotasks))
        self.logs.debug('Sockets: %s', len(self.running_sockets))
        self.logs.debug('Timers: %s', len(self.running_timers))

        self.running_iothreads.clear()
        self.running_threads.clear()
        self.running_iotasks.clear()
        self.running_sockets.clear()
        self.running_timers.clear()
        self.Loader.ModuleUtils.DB_MODULES.clear()

        '''
        del (self.Loader.ModuleUtils.DB_MODULES,
             self.running_iothreads,
             self.running_threads,
             self.running_iotasks,
             self.running_sockets)
        '''
        # CLOSING DATABASE ENGINE.
        self.db_close()
